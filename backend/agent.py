import os
import re
import glob
import base64
import mimetypes
import threading
import html as html_lib
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pypdf import PdfReader
from typing import TypedDict, Optional
from langgraph.graph import StateGraph, END
from langchain_openai import ChatOpenAI
from langchain_core.prompts import PromptTemplate
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from xhtml2pdf import pisa

load_dotenv()

# =====================================================================
# Country registry — fully convention-driven, zero hardcoded country
# list. Adding a new country to this pipeline is a pure file-drop:
# save a "cv_<slug>.md" next to cv.md (Germany's file, kept unprefixed
# for backward compatibility with the original single-country setup),
# and every endpoint, the cache, and the cover letter's fact-grounding
# pick it up automatically — no code change anywhere in this file or
# in main.py/app.py is required for the new country to work.
# =====================================================================

# Display name and flag are cosmetic only (UI polish) and fall back to
# a generic title-cased slug + globe emoji for any country not listed
# here, so an unrecognized future slug still works end to end, just
# without custom branding until someone adds an entry below.
_COUNTRY_DISPLAY_NAMES = {
    "germany": "Germany",
    "netherlands": "Netherlands",
    "uk": "United Kingdom",
    "ireland": "Ireland",
    "austria": "Austria",
    "sweden": "Sweden",
    "canada": "Canada",
    "denmark": "Denmark",
    "finland": "Finland",
    "norway": "Norway",
    "india": "India",
    "spain": "Spain",
    "switzerland": "Switzerland",
    "france": "France",
    "poland": "Poland",
    "belgium": "Belgium",
    "luxembourg": "Luxembourg",
    "italy": "Italy",
    "portugal": "Portugal",
    "czech_republic": "Czech Republic",
    "romania": "Romania",
    "hungary": "Hungary",
    "bulgaria": "Bulgaria",
    "croatia": "Croatia",
    "cyprus": "Cyprus",
    "estonia": "Estonia",
    "greece": "Greece",
    "iceland": "Iceland",
    "latvia": "Latvia",
    "lithuania": "Lithuania",
    "malta": "Malta",
    "serbia": "Serbia",
    "slovakia": "Slovakia",
    "slovenia": "Slovenia",
}
_COUNTRY_FLAGS = {
    "germany": "🇩🇪",
    "netherlands": "🇳🇱",
    "uk": "🇬🇧",
    "ireland": "🇮🇪",
    "austria": "🇦🇹",
    "sweden": "🇸🇪",
    "canada": "🇨🇦",
    "denmark": "🇩🇰",
    "finland": "🇫🇮",
    "norway": "🇳🇴",
    "india": "🇮🇳",
    "spain": "🇪🇸",
    "switzerland": "🇨🇭",
    "france": "🇫🇷",
    "poland": "🇵🇱",
    "belgium": "🇧🇪",
    "luxembourg": "🇱🇺",
    "italy": "🇮🇹",
    "portugal": "🇵🇹",
    "czech_republic": "🇨🇿",
    "romania": "🇷🇴",
    "hungary": "🇭🇺",
    "bulgaria": "🇧🇬",
    "croatia": "🇭🇷",
    "cyprus": "🇨🇾",
    "estonia": "🇪🇪",
    "greece": "🇬🇷",
    "iceland": "🇮🇸",
    "latvia": "🇱🇻",
    "lithuania": "🇱🇹",
    "malta": "🇲🇹",
    "serbia": "🇷🇸",
    "slovakia": "🇸🇰",
    "slovenia": "🇸🇮",
}

# One accent color per country for the rendered CV PDF. Deliberately NOT
# literal flag colors (red/gold, orange, etc. read as loud/unprofessional
# on a CV and can look like political branding) — each is a refined,
# print-safe dark hue that nods to the country's design/business culture
# while staying ATS-neutral and readable: British racing green for the
# UK, an emerald distinct from it for Ireland, a Delft-blue-inspired
# petrol for the Netherlands, a cool Scandinavian blue for Sweden, a
# European wine/burgundy for Austria next to Germany's existing navy,
# a muted, desaturated maple red for Canada (a nod to the flag without
# reading as loud or political on a CV), a warm muted terracotta for
# Denmark, a cool slate blue-grey for Finland (distinct from
# Sweden's navy, nodding to Finnish design minimalism), and a muted
# fjord green for Norway, distinct from the UK/Ireland greens and
# Netherlands petrol, and a muted plum/indigo for India — distinct
# from every other hue here and deliberately not the flag's literal
# saffron/green, which would read as political on a CV. Spain gets a
# warm toasted sienna (Mediterranean, not the flag's literal red/gold),
# and Switzerland a deep alpine slate blue-grey (precise, understated,
# distinct from Finland's lighter slate and Germany's brighter navy),
# again deliberately not the flag's literal red.
_COUNTRY_ACCENT = {
    "germany": "#1F4E79",
    "austria": "#7A2E3D",
    "uk": "#0B3D2E",
    "ireland": "#0F5132",
    "netherlands": "#0B5D63",
    "sweden": "#1B4965",
    "canada": "#9E1B32",
    "denmark": "#B1543F",
    "finland": "#4B5D67",
    "norway": "#2E4B3F",
    "india": "#5B3A70",
    "spain": "#8B4A2E",
    "switzerland": "#33475B",
    "france": "#2E2E35",
    "poland": "#7D6240",
    "belgium": "#5A2A4D",
    "luxembourg": "#55565C",
    "italy": "#5C4B38",
    "portugal": "#2E5057",
    "czech_republic": "#2C3E60",
    "romania": "#3A3B6B",
    "hungary": "#6B3D2C",
    "bulgaria": "#4A1E58",
    "croatia": "#1A4A38",
    "cyprus": "#6B4A1A",
    "estonia": "#1A3E4E",
    "greece": "#1E2E6B",
    "iceland": "#2A3844",
    "latvia": "#7A2040",
    "lithuania": "#1A4E2A",
    "malta": "#7A4A2A",
    "serbia": "#3A1E4A",
    "slovakia": "#2E3E5A",
    "slovenia": "#1E4850",
}
_DEFAULT_ACCENT = "#1F4E79"

def country_accent(slug: str) -> str:
    return _COUNTRY_ACCENT.get(slug, _DEFAULT_ACCENT)

def slugify_country(country: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (country or "").strip().lower()).strip("_")

def country_display_name(slug: str) -> str:
    return _COUNTRY_DISPLAY_NAMES.get(slug, slug.replace("_", " ").title() if slug else "Unknown")

def country_flag(slug: str) -> str:
    return _COUNTRY_FLAGS.get(slug, "🌍")

def canonical_country_slug(country: str) -> str:
    slug = slugify_country(country)
    return "germany" if slug in ("", "germany", "de", "deutschland") else slug

def cv_filename_for_country(country: str) -> str:
    """Pure name resolution, no filesystem I/O — callers check existence
    themselves against whichever directory (local or storage bucket)
    they resolve files from. Lives under templates/cv/."""
    slug = canonical_country_slug(country)
    return "cv.md" if slug == "germany" else f"cv_{slug}.md"

def cl_filename_for_country(country: str) -> str:
    """Same convention as cv_filename_for_country, for the cover letter
    reference template. Lives under "templates/cover letter/". A country
    with a cv_<slug>.md but no matching cover_letter_template_<slug>.html
    yet is still fully functional — callers fall back to the shared
    (Germany) template, since it's structure/CSS/tone reference only and
    never a source of facts (see write_cover_letter's zero-hallucination
    rule), so reusing it across countries is always safe."""
    slug = canonical_country_slug(country)
    return "cover_letter_template.html" if slug == "germany" else f"cover_letter_template_{slug}.html"

def discover_countries(base_dir: str) -> list[dict]:
    """Scans base_dir for cv.md plus every cv_<slug>.md and returns the
    full list of countries this deployment currently supports. This is
    what makes the pipeline self-describing: the API and the extension
    both call this instead of hardcoding a country list, so a newly
    dropped-in cv_<slug>.md file appears everywhere automatically."""
    countries = []
    if os.path.exists(os.path.join(base_dir, "cv.md")):
        countries.append({"slug": "germany", "name": country_display_name("germany"), "flag": country_flag("germany")})
    for path in sorted(glob.glob(os.path.join(base_dir, "cv_*.md"))):
        slug = os.path.splitext(os.path.basename(path))[0][len("cv_"):]
        countries.append({"slug": slug, "name": country_display_name(slug), "flag": country_flag(slug)})
    return countries

# timeout + bounded retries: don't hang a request forever on a flaky
# upstream call, but tolerate one transient network blip. max_retries=1
# (not 2) deliberately: each attempt can wait up to `timeout` seconds
# before retrying, so 2 retries means a single slow-but-not-failing
# response can silently stack into 3x30s = 90s for ONE logical call —
# exactly the "stuck for a long time, not erroring, not progressing"
# symptom the cover letter path (which can need two such calls back to
# back — see render_cover_letter_pdf) was showing. One retry still
# absorbs a genuine transient blip without letting worst-case latency
# triple.
llm = ChatOpenAI(model="gpt-4o-mini", temperature=0, timeout=30, max_retries=1)

# Requirement extraction only needs a short keyword/skill list, not prose.
# Capping output tokens cuts cost and latency with no loss of the signal
# the downstream tailoring step actually uses.
extract_llm = ChatOpenAI(model="gpt-4o-mini", temperature=0, timeout=30, max_retries=1, max_tokens=300)

def html_to_pdf_bytes(html: str) -> bytes:
    """Render generated HTML into PDF bytes.

    Both the CV and the cover letter must always be delivered as a
    PDF — never as raw HTML, Markdown, or JSON text.
    """
    buf = BytesIO()
    result = pisa.CreatePDF(src=html, dest=buf)
    if result.err:
        raise RuntimeError("Failed to render HTML to PDF.")
    return buf.getvalue()

# =====================================================================
# cv.md parsing — deterministic, not LLM-dependent, so the structure
# feeding the PDF template never drifts from cv.md's actual sections.
# =====================================================================

def _clean_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url.strip()).rstrip("/")

def _section(md_text: str, name: str) -> str:
    m = re.search(rf"##\s+{name}\s*\n(.*?)(?=\n---|\n##\s|\Z)", md_text, re.DOTALL)
    return m.group(1).strip() if m else ""

def parse_base_cv(md_text: str) -> dict:
    """Parse cv.md's fixed structure into a plain dict the PDF template renders."""
    data = {}

    name_m = re.search(r"^#\s+(.+)$", md_text, re.MULTILINE)
    data["name"] = name_m.group(1).strip() if name_m else ""

    title_m = re.search(r"\*\*(.+?)\*\*\s*\n\n\*\*Contact\*\*", md_text, re.DOTALL)
    data["title"] = title_m.group(1).strip() if title_m else ""

    contact = {}
    contact_m = re.search(r"\*\*Contact\*\*\s*\n((?:- .+\n?)+)", md_text)
    if contact_m:
        for line in contact_m.group(1).strip().split("\n"):
            m = re.match(r"-\s*(\w+):\s*(.+)", line.strip())
            if m:
                contact[m.group(1).lower()] = m.group(2).strip()
    data["contact"] = contact

    data["summary"] = _section(md_text, "SUMMARY")

    skills = {}
    for block in re.split(r"\n{2,}", _section(md_text, "SKILLS")):
        m = re.match(r"\*\*(.+?):\*\*\s*\n?(.*)", block.strip(), re.DOTALL)
        if m:
            skills[m.group(1).strip()] = re.sub(r"\s+", " ", m.group(2)).strip()
    data["skills"] = skills

    experience = []
    for block in re.split(r"\n{2,}(?=\*\*)", _section(md_text, "WORK EXPERIENCE")):
        block = block.strip()
        if not block:
            continue
        m = re.match(r"\*\*(.+?)\*\*\s*[,—]\s*(.+?)\s*\n\*(.+?)\*\s*\|\s*(.+)", block)
        bullets = re.findall(r"^-\s+(.+)$", block, re.MULTILINE)
        if m:
            experience.append({
                "company": m.group(1).strip(),
                "location": m.group(2).strip(),
                "role": m.group(3).strip(),
                "dates": m.group(4).strip(),
                "bullets": bullets,
            })
    data["experience"] = experience

    education = []
    for block in re.split(r"\n{2,}(?=\*\*)", _section(md_text, "EDUCATION")):
        block = block.strip()
        if not block:
            continue
        m = re.match(r"\*\*(.+?)\*\*\s*[,—]\s*(.+?)\s*\n\*(.+?)\*\s*\|\s*(.+)", block)
        if m:
            degree = re.sub(r"\s*[–-]\s*", ", ", m.group(3).strip(), count=1)
            education.append({
                "institution": m.group(1).strip(),
                "location": m.group(2).strip(),
                "degree": degree,
                "dates": m.group(4).strip(),
            })
    data["education"] = education

    languages = []
    for line in _section(md_text, "LANGUAGES").split("\n"):
        # Supports "Name, Level" (Fluent/Native, used by most countries),
        # "Name: CEFR-code" (Germany's reference format), and the older
        # "Name — Level" form for any file that still uses it.
        m = re.match(r"(.+?)\s*[:—,]\s*(.+)", line.strip())
        if m:
            languages.append((m.group(1).strip(), m.group(2).strip()))
    data["languages"] = languages

    certificates = []
    for line in _section(md_text, "CERTIFICATIONS").split("\n"):
        line = line.strip().lstrip("- ").strip()
        if not line:
            continue
        m = re.match(r"(.+?)\s*[:—,]\s*(.+)", line)
        certificates.append((m.group(1).strip(), m.group(2).strip()) if m else (line, ""))
    data["certificates"] = certificates

    publications = []
    for block in re.split(r"\n{2,}(?=\*\*)", _section(md_text, "PUBLICATIONS")):
        lines_ = [l.strip() for l in block.strip().split("\n") if l.strip()]
        if not lines_:
            continue
        title_m = re.match(r"\*\*(.+?)\*\*", lines_[0])
        publications.append({
            "title": title_m.group(1).strip() if title_m else lines_[0],
            "venue": lines_[1] if len(lines_) > 1 else "",
        })
    data["publications"] = publications

    if not data["experience"]:
        raise RuntimeError("Failed to parse WORK EXPERIENCE from cv.md — check its format.")

    return data

# =====================================================================
# LLM tailoring — only the profile paragraph and bullet wording are
# rewritten per job description. Job titles, companies, dates,
# education, skills, languages, certificates, publications are never
# touched by the LLM, so the rendered PDF's structure can never drift.
# =====================================================================

class TailoredExperience(BaseModel):
    bullets: list[str] = Field(description="Tailored bullet points for this role, same count as the original.")

class TailoredCV(BaseModel):
    title: str = Field(description="2-5 word professional headline that matches the exact job title/role stated in the JD (or the closest fitting title if the JD states none). Must change to fit each JD, never default to the candidate's original headline.")
    profile: str = Field(description="Tailored 2-3 sentence profile summary.")
    experience: list[TailoredExperience] = Field(description="One entry per job, same order as given, same bullet count per job as the original.")

tailor_llm = llm.with_structured_output(TailoredCV)

class AgentState(TypedDict):
    jd_text: str
    country: str
    base_cv: Optional[str]
    base_cl: Optional[str]
    extracted_requirements: str
    optimized_cv: Optional[bytes]
    optimized_cl: Optional[str]

# Modern, ATS-first CV norms that hold across every supported country's
# tech/data job market today — no photo, no date of birth, no marital
# status or nationality field. Germany/Austria's older Lebenslauf
# tradition (photo + personal data) is fading fast for ATS-screened
# roles and was never the norm in the UK/Ireland/Netherlands/Sweden, so
# this single directive is safe and accurate for all of them rather
# than assuming one country's convention applies everywhere.
_CV_NORMS_DIRECTIVE = (
    "Follow modern, ATS-first CV conventions for the {country} job market: "
    "no photograph, no date of birth, no marital status, no nationality field, "
    "and no other personal/demographic data beyond the contact block above — "
    "these are not required or expected by employers there, regardless of any "
    "older national tradition that may still exist."
)

# Shared wording-style rules applied to every generated document (CV and
# cover letter, every country). Kept in one place so the two prompts can
# never drift apart on tone, and so a future country only needs its own
# cultural note (see _COUNTRY_CV_NOTES / _COUNTRY_CL_NOTES above) layered
# on top of these universal rules rather than restating them.
_HUMAN_LANGUAGE_RULES = (
    "STRICT WRITING STYLE RULES, apply to every word you write:\n"
    "   - NEVER use an em dash or en dash character. If a sentence wants one, "
    "use a comma or split it into two short sentences instead.\n"
    "   - Use plain, everyday words. Avoid complex, fancy, or overly formal "
    "vocabulary. Prefer short, common words over long or technical-sounding ones.\n"
    "   - Avoid stock AI phrasing and buzzwords entirely: words like delve, "
    "furthermore, moreover, robust, leverage, utilize, boast, paramount, "
    "tapestry, landscape, realm, elevate, seamless, unleash, game-changer, "
    "cutting-edge, synergy, holistic, dynamic individual, passionate about, "
    "I am excited to, I believe I would be a great fit, in today's fast-paced "
    "world. Use a simple everyday word instead (e.g. use, use, use, claim, "
    "most important).\n"
    "   - Vary sentence length naturally, the way a real person writes. Do not "
    "make every sentence the same length or start several sentences the same way.\n"
    "   - The tone throughout must be polite, humble, respectful, and genuinely "
    "warm, while still being confident, clear, and impactful. Never boastful "
    "or arrogant.\n"
    "   - The result must read as written by a real human being, not by an AI "
    "system or any AI writing tool, and must not trip AI-content detectors. "
    "If any phrase sounds like something an AI would typically write, rewrite it "
    "in plainer, more personal words."
)

# Light, current (as of this pipeline's 2026 build) per-market notes on top
# of the universal norms above — length expectations and emphasis differ
# enough by country that one blanket instruction undersells the nuance.
# Keyed by the same canonical slug used everywhere else in this file, so a
# newly added cv_<slug>.md without an entry here just gets the sane default
# instead of failing.
_COUNTRY_CV_NOTES = {
    "germany": "Keep it concise and skills-first; the formal, multi-page Lebenslauf tradition is fading in tech/data hiring in favor of a tight, achievement-driven 1-2 page CV. Use ATS-safe formatting — a clean text-based PDF; complex graphics and table-heavy layouts break German ATS parsers. GitHub and portfolio links are valued by German tech employers.",
    "austria": "Keep it concise and skills-first; the formal, multi-page Lebenslauf tradition is fading in tech/data hiring in favor of a tight, achievement-driven 1-2 page CV.",
    "uk": "Favor a tight 1-2 page CV with strong action verbs and quantified impact up front; UK recruiters skim fast. No photo and no date of birth — these are both illegal discrimination risks in UK hiring and will immediately flag an application as non-compliant. Work experience leads, then education. A GitHub or portfolio link is explicitly valued by UK data science and tech employers.",
    "ireland": "Favor a tight 1-2 page CV with strong action verbs and quantified impact up front, similar to UK norms. No photo and no date of birth. Dublin is an international hub where UK/US-style CVs (no photo, concise, results-first) are entirely standard; a GitHub or portfolio link is valued by tech employers there.",
    "netherlands": "Keep it direct and concise (max 2 pages), leading with concrete skills and results over self-promotional language. A cover letter (called 'motivatiebrief') is expected and treated as a mandatory part of the application — Dutch hiring managers view applications without one as incomplete. Amsterdam is an international hub where UK/US-style CVs without photos are fully standard.",
    "sweden": "Keep it concise (1-2 pages) and understated; let quantified results speak rather than self-promotional language.",
    "canada": "Follow Canadian resume conventions: reverse-chronological, achievement-driven, 1-2 pages, quantified bullet points, no personal pronouns; if work authorization status is already stated in the base CV, keep it, since Canadian employers value a candidate who can self-identify as not needing sponsorship.",
    "denmark": "Keep it concise (1-2 pages) and direct, reflecting Denmark's flat, informal, non-hierarchical workplace culture; lead with concrete, quantified results over formal titles or self-promotion.",
    "finland": "Keep it concise (1-2 pages), modest, and matter-of-fact; Finnish employers value understatement and directness, so let quantified results speak rather than self-promotional language. Match the CV and cover letter language to the job ad: English for English-language postings, Finnish for Finnish-language postings; for international tech companies posting in English, English is fully accepted and preferred.",
    "norway": "Keep it concise (1-2 pages), direct, and egalitarian in tone; Norwegian employers value flat hierarchy and understated competence over self-promotion, so let quantified results carry the weight. Use ATS-safe formatting: avoid decorative horizontal rules and italic fonts, since Norwegian ATS scanners can fail to parse them correctly.",
    "india": "Keep it concise (1-2 pages) and skills-first; Indian tech/data hiring is increasingly ATS-driven and keyword-heavy, so lead with concrete, quantified achievements and exact tool/technology names from the JD. The candidate is already based in India, so frame this as a local, immediately-available candidate rather than someone relocating.",
    "spain": "Keep it concise and skills-first (1-2 pages); Spanish tech/data hiring at multinationals follows the same ATS-first, achievement-driven norms as the rest of the EU, but the profile summary can read a touch warmer and more relational than Nordic understatement, without losing focus on quantified results.",
    "switzerland": "Keep it precise, complete, and meticulously quantified (1-2 pages); Swiss employers expect a high standard of detail and accuracy on every bullet, and value understated competence over self-promotion, similar to German-speaking workplace norms but with even less tolerance for vague or unverified claims.",
    "france": "Keep it concise and skills-first (1-2 pages); French tech/data hiring at multinationals follows ATS-first, achievement-driven norms, with a profile summary that can read slightly more polished and structured than Nordic bluntness, while staying focused on clear, quantified results.",
    "poland": "Keep it concise and skills-first (1-2 pages), ATS and keyword-heavy; Polish tech hiring is largely agency and ATS-driven, so lead with concrete, quantified achievements and exact tool names from the job description, similar to UK norms. If applying directly to a Polish company (not a multinational's global ATS portal), include a standard GDPR personal-data consent clause at the footer of the CV — the standard one-line 'I hereby consent to the processing of my personal data for recruitment purposes' clause — Polish HR legally expects it and will reject applications without it.",
    "belgium": "Keep it concise, direct, and skills-first (1-2 pages); Belgian tech/data hiring blends Dutch directness with a touch of French-style structure, so stay clear and results-focused without over-explaining.",
    "luxembourg": "Keep it concise and skills-first (1-2 pages); Luxembourg's workforce is highly international and multilingual, so stay clear, ATS-friendly, and results-focused, since many readers may not be native English speakers.",
    "italy": "Keep it concise and skills-first (1-2 pages); Italian tech/data hiring at multinationals is ATS-first and achievement-driven, with a profile summary that can read slightly warmer and more relationship-oriented than Nordic bluntness, while staying focused on clear, quantified results.",
    "portugal": "Keep it concise and skills-first (1-2 pages); Portugal's tech/data market is internationally oriented and fast-growing — Lisbon and Porto host a thriving startup and scaleup ecosystem, plus multinationals including Cloudflare and Volkswagen Digital Solutions — so follow ATS-first, achievement-driven norms and use an internationally accessible, forward-looking writing style.",
    "czech_republic": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Prague multinationals follow Western EU ATS-first, achievement-driven norms, so lead with concrete, quantified results and exact technology names from the job description.",
    "romania": "Keep it concise, ATS-driven, and skills-first (1-2 pages); Romanian tech/data hiring is internationally oriented and highly competitive — Adobe, Oracle, Microsoft, and Amazon all have major engineering teams in Bucharest and Cluj-Napoca — so lead with quantified achievements and precise technology keywords from the job description; position the candidate as a high-calibre engineer, never as a cost-efficient hire.",
    "hungary": "Keep it concise, ATS-first, and skills-first (1-2 pages); Budapest hosts engineering and R&D teams for Google, Apple, Morgan Stanley, and Deutsche Telekom as well as homegrown companies like Prezi and Bitrise, so follow Western EU achievement-driven norms and lead with quantified results and exact technology names from the job description.",
    "bulgaria": "Keep it concise, ATS-driven, and skills-first (1-2 pages); Sofia's tech market is growing rapidly, with companies like Telerik, Progress Software, and SAP Bulgaria seeking strong ML and data engineering talent; lead with quantified achievements and precise technology keywords, and position the candidate as a high-calibre engineer.",
    "croatia": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Zagreb's tech sector is maturing with companies like Infinum and Nsoft, and international multinationals hiring in Croatia follow Western EU ATS-first, achievement-driven norms; lead with concrete, quantified results.",
    "cyprus": "Keep it concise, internationally oriented, and skills-first (1-2 pages); Cyprus's tech and fintech market in Limassol and Nicosia is highly international, so follow ATS-first norms, lead with quantified achievements, and use a clear, internationally accessible writing style.",
    "estonia": "Keep it concise, technically precise, and skills-first (1-2 pages); Estonia is one of Europe's most digitally advanced nations, with companies like Bolt, Pipedrive, and Wise setting high technical bars; lead with quantified achievements, exact technology names, and reflect Estonia's reputation for digital innovation.",
    "greece": "Keep it concise, ATS-driven, and skills-first (1-2 pages); Athens-based tech companies like Workable and Skroutz, and international multinationals hiring in Greece, follow Western EU achievement-driven norms; lead with concrete, quantified results and exact technology keywords.",
    "iceland": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Iceland's small but innovative tech sector includes companies like CCP Games and Tempo (Atlassian); lead with quantified achievements and reflect a quality-focused, innovative approach aligned with Iceland's entrepreneurial culture.",
    "latvia": "Keep it concise, ATS-friendly, and skills-first (1-2 pages); Riga's tech market includes Scandinavian and German technology firms with Latvian engineering presence; follow Western EU ATS-first, achievement-driven norms and lead with quantified results and precise technology keywords.",
    "lithuania": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Vilnius is home to major fintech companies including Revolut and Vinted, and international tech companies with Lithuanian engineering teams; lead with quantified achievements, fintech-relevant experience, and exact technology keywords.",
    "malta": "Keep it concise, internationally oriented, and skills-first (1-2 pages); Malta's English-speaking market includes fintech, iGaming technology, and international tech companies; follow ATS-first, achievement-driven norms and use a clear, professional, internationally accessible writing style.",
    "serbia": "Keep it concise, ATS-driven, and skills-first (1-2 pages); Belgrade's tech sector includes companies like NCR, Nordeus, Levi9, and Microsoft Serbia; follow Western EU achievement-driven norms, lead with quantified results and exact technology keywords, and position the candidate as a high-calibre engineer.",
    "slovakia": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Bratislava hosts multinationals including AT&T, Accenture, PwC, and IBM with significant Slovak engineering teams; follow Western EU ATS-first, achievement-driven norms and lead with quantified results and precise technology keywords.",
    "slovenia": "Keep it concise, technically rigorous, and skills-first (1-2 pages); Ljubljana's tech sector includes companies like Zemanta and Outfit7, and international multinationals; follow Western EU ATS-first, achievement-driven norms and lead with concrete, quantified results and exact technology keywords.",
}
_DEFAULT_CV_NOTE = "Follow concise, ATS-first, achievement-driven international CV conventions."

def _country_cv_guidance(slug: str) -> str:
    return _CV_NORMS_DIRECTIVE + " " + _COUNTRY_CV_NOTES.get(slug, _DEFAULT_CV_NOTE)

# Same idea for the cover letter's tone — hiring culture affects how a
# letter should read even when the underlying facts and structure (handled
# elsewhere, see write_cover_letter) stay identical.
_COUNTRY_CL_NOTES = {
    "germany": "Keep the tone professional and warm, not stiff or overly formal.",
    "austria": "Keep the tone professional and warm, not stiff or overly formal.",
    "uk": "Keep the tone professional but personable and fairly concise, not overly formal.",
    "ireland": "Keep the tone warm, personable, and conversational while staying professional.",
    "netherlands": "Keep the tone direct, concise, and down-to-earth rather than self-promotional. The Dutch cover letter ('motivatiebrief') is taken seriously as a mandatory application component — Dutch hiring managers read it closely to assess fit and motivation, so make it specific and genuinely personalized rather than generic.",
    "sweden": "Keep the tone modest and down-to-earth rather than self-promotional, matching Swedish workplace culture. Limit the cover letter to 1 page — Swedish career guides consistently advise 1 A4 page maximum for the cover letter.",
    "canada": "Keep the tone professional, friendly, and straightforward, similar to US norms but slightly warmer; briefly note existing Canadian work authorization if relevant so the employer can self-select.",
    "denmark": "Keep the tone warm, informal, and direct, reflecting Denmark's flat, non-hierarchical workplace culture; avoid overly formal or self-promotional language. Keep the cover letter to 1 page maximum — Danish career guides advise 1 A4 page as the standard cover letter length.",
    "finland": "Keep the tone modest, direct, and understated, reflecting Finnish workplace culture; avoid overt self-promotion or flattery. Write the cover letter in the same language as the job ad — English for English-language postings, Finnish for Finnish-language postings. ATS keyword alignment matters strongly in the Finnish market.",
    "norway": "Keep the tone direct, modest, and egalitarian, reflecting Norway's flat, non-hierarchical workplace culture; avoid overt self-promotion or flattery.",
    "india": "Keep the tone professional, respectful, and warm, slightly more formal than casual Western startup tone but never stiff; the candidate already lives locally and is immediately available, so do not mention relocation or visa sponsorship.",
    "spain": "Keep the tone professional and genuinely warm, leaning slightly more personable and relationship-oriented than Nordic directness, reflecting Spanish workplace culture, while staying concise and results-focused.",
    "switzerland": "Keep the tone precise, professional, and understated, reflecting Swiss workplace culture's emphasis on quality and substance over flattery; modest and matter-of-fact, never boastful, similar to German-speaking norms but slightly more formal and reserved.",
    "france": "Keep the tone professional, warm, and a touch more polished and structured than UK or Irish informality, reflecting French business culture, while staying clear and friendly rather than stiff. For multinational tech companies posting in English, an English cover letter is fully accepted; for French-language postings at French firms, write in French.",
    "poland": "Keep the tone professional, direct, and modest, avoiding overt self-promotion, reflecting Central European practicality, while still staying warm and personable.",
    "belgium": "Keep the tone professional, warm, and moderately formal, blending Dutch directness with a touch of French-style politeness, matching Belgium's multinational business culture.",
    "luxembourg": "Keep the tone professional, warm, and clearly written for an international audience, reflecting Luxembourg's highly multinational and multilingual workforce. A strong cover letter is a mandatory part of the Luxembourg application — hiring managers there read it seriously. Many Luxembourg positions are filled through professional networks, so if any connection or referral can be mentioned authentically, do so.",
    "italy": "Keep the tone professional and genuinely warm, slightly more relationship-oriented than Nordic directness, reflecting Italian business culture, while staying concise, results-focused, and never effusive.",
    "portugal": "Keep the tone professional, warm, and internationally accessible, reflecting Portugal's outward-looking tech culture, while staying concise and clearly results-focused.",
    "czech_republic": "Keep the tone professional, direct, and technically precise, reflecting Central European practicality and Prague's internationally oriented business culture, while staying warm and personable.",
    "romania": "Keep the tone professional, direct, and results-focused, reflecting the internationally oriented nature of Romanian tech hiring; Romania's tech sector is known for strong engineering quality, so position the candidate as a high-calibre engineer rather than a cost play — stay warm and personable rather than stiff.",
    "hungary": "Keep the tone professional, warm, and clear, reflecting Budapest's internationally connected business culture, while staying modest and results-focused rather than boastful.",
    "bulgaria": "Keep the tone professional, direct, and results-focused, reflecting Sofia's growing tech sector; position the candidate as a high-calibre engineer and stay warm and personable rather than stiff.",
    "croatia": "Keep the tone professional, warm, and detail-oriented, reflecting Zagreb's quality-driven tech culture, while staying concise and results-focused.",
    "cyprus": "Keep the tone professional, warm, and internationally accessible, reflecting Cyprus's highly international fintech and tech market, while staying concise and clearly results-focused.",
    "estonia": "Keep the tone professional, direct, and technically precise, reflecting Estonia's digital-first culture; stay modest and results-focused, letting quantified achievements carry the weight.",
    "greece": "Keep the tone professional, warm, and technically rigorous, reflecting Greek tech culture's blend of international standards and Mediterranean warmth, while staying concise and clearly results-focused.",
    "iceland": "Keep the tone professional, innovative, and quality-focused, reflecting Iceland's entrepreneurial tech culture, while staying modest and results-driven rather than boastful.",
    "latvia": "Keep the tone professional, methodical, and results-driven, reflecting Latvia's pragmatic business culture, while staying warm and personable.",
    "lithuania": "Keep the tone professional, technically precise, and fintech-aware, reflecting Vilnius's strong fintech ecosystem, while staying warm and results-focused.",
    "malta": "Keep the tone professional, warm, and internationally accessible, reflecting Malta's English-speaking international business environment, while staying concise and results-focused.",
    "serbia": "Keep the tone professional, technically rigorous, and results-driven, reflecting Belgrade's strong engineering culture, while staying warm and personable rather than stiff.",
    "slovakia": "Keep the tone professional, technically precise, and delivery-focused, reflecting Bratislava's multinational tech environment, while staying warm and results-focused.",
    "slovenia": "Keep the tone professional, quality-focused, and technically rigorous, reflecting Ljubljana's Alpine business culture and high standards, while staying warm and results-driven.",
}
_DEFAULT_CL_NOTE = "Keep the tone professional, warm, and genuinely human."

def _country_cl_guidance(slug: str) -> str:
    return _COUNTRY_CL_NOTES.get(slug, _DEFAULT_CL_NOTE)

# =====================================================================
# Singleflight lock — now that the API layer deliberately fires the
# company-name extraction concurrently with the main CV/CL pipeline
# (see main.py/app.py), two requests racing on the SAME jd_text can
# both miss the lru_cache before either result lands, each triggering
# a redundant LLM call. A per-key lock makes every call after the first
# for a given jd_text simply wait for the in-flight one's cached
# result instead of duplicating the request — correctness and cost are
# both preserved under concurrency, latency isn't, since this only
# matters for clashing duplicate text.
# =====================================================================
_singleflight_locks: dict[str, threading.Lock] = {}
_singleflight_guard = threading.Lock()

def _singleflight(key: str):
    with _singleflight_guard:
        lock = _singleflight_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _singleflight_locks[key] = lock
        return lock

_EXTRACT_PROMPT = PromptTemplate.from_template(
    "Analyze the following job description carefully. "
    "Extract the core technical skills, soft skills, key responsibilities, "
    "and any important keywords that an applicant must demonstrate. "
    "Respond ONLY as a compact bullet list, no preamble, no commentary, "
    "under 150 words.\n\nJD:\n{jd_text}"
)
_extract_chain = _EXTRACT_PROMPT | extract_llm

@lru_cache(maxsize=256)
def _extract_requirements_cached(jd_text: str) -> str:
    """Same JD text always yields the same requirements (temperature=0),
    so a repeat JD — from a retry, or a user hitting both /optimize and
    /cover_letter for one posting — skips this LLM call entirely."""
    return _extract_chain.invoke({"jd_text": jd_text}).content

def extract_requirements(state: AgentState):
    """Analyzes JD and extracts core requirements."""
    jd_text = state["jd_text"]
    with _singleflight(f"requirements:{jd_text}"):
        return {"extracted_requirements": _extract_requirements_cached(jd_text)}

# =====================================================================
# Company name extraction — lets API callers build a filename unique
# per job posting (e.g. "Sayam-Kumar-CV-Google.pdf") instead of a
# generic, collision-prone one. Cheap, capped-token, cached call, kept
# separate from requirement extraction so the two can be reasoned
# about and tested independently.
# =====================================================================
_COMPANY_PROMPT = PromptTemplate.from_template(
    "Extract ONLY the hiring company's name from the job description below. "
    "Respond with the company name alone — no punctuation, no explanation, "
    "no 'Company:' prefix or quotes. If the job description does not clearly "
    "state a company name, respond with exactly: Unknown.\n\nJD:\n{jd_text}"
)
_company_chain = _COMPANY_PROMPT | extract_llm

@lru_cache(maxsize=256)
def _extract_company_name_cached(jd_text: str) -> str:
    """Cached on jd_text alone, so this is shared across every country
    variant and across both /optimize and /cover_letter for the same
    posting — at most one extra LLM call per unique JD, ever."""
    return _company_chain.invoke({"jd_text": jd_text}).content.strip()

def extract_company_name(jd_text: str) -> str:
    with _singleflight(f"company:{jd_text}"):
        return _extract_company_name_cached(jd_text)

_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9]+")

def sanitize_filename_segment(text: str, fallback: str = "Company") -> str:
    """Turns an arbitrary extracted string into a safe filename segment.
    Falls back to a generic placeholder for empty/unknown extractions
    so a PDF never gets a blank or malformed filename."""
    text = (text or "").strip()
    if not text or text.lower() in ("unknown", "n/a", "na", "none", ""):
        return fallback
    cleaned = _FILENAME_UNSAFE_RE.sub("-", text).strip("-")
    return cleaned or fallback

def _tailor_and_render_cv(requirements: str, jd_text: str, base_cv_md: str, country: str = "germany") -> bytes:
    data = parse_base_cv(base_cv_md)
    country_slug = canonical_country_slug(country)
    country_name = country_display_name(country_slug)

    jobs_summary = "\n\n".join(
        f"Job {i+1}: {job['role']} at {job['company']}\nOriginal bullets:\n" +
        "\n".join(f"- {b}" for b in job["bullets"])
        for i, job in enumerate(data["experience"])
    )

    # Static instructions and the candidate's (per-deployment-constant)
    # profile/experience come first, JD-derived requirements last. OpenAI
    # caches a matching prompt prefix automatically — since this entire
    # prefix is identical on every single request (same base_cv), every
    # call after the first pays full price only for the short dynamic
    # tail, cutting input cost and latency on the bulk of the prompt.
    prompt = PromptTemplate.from_template(
        "You are an expert career coach tailoring a CV for the {country} job market to a "
        "specific job description. The result must meet world-class professional standards "
        "for that market, the kind of CV a top local recruiter would call excellent, not just "
        "acceptable.\n\n"
        + _country_cv_guidance(country_slug) + "\n\n"
        "Your task:\n"
        "1. Write a new 2-5 word professional headline (the line directly under the "
        "candidate's name, e.g. 'Senior Data Scientist' or 'AI Engineer & MLOps Specialist'). "
        "This headline MUST ALWAYS change to match the exact job title stated in the JD below. "
        "If the JD states no explicit title, infer the closest fitting 2-5 word title from its "
        "responsibilities. NEVER reuse the candidate's original headline verbatim unless it "
        "happens to be an exact match for the JD's title — a generic or stale headline is a failure.\n"
        "2. Rewrite the profile summary to emphasize fit for this specific role. It MUST read as "
        "written specifically for this JD, not a generic summary — reference the role's actual "
        "focus areas from the requirements below.\n"
        "3. Rewrite each job's bullet points, keeping the EXACT SAME NUMBER of bullets per job, "
        "formatted using the XYZ framework: 'Accomplished [X] as measured by [Y], by doing [Z]'.\n"
        "4. Inject relevant keywords from the JD naturally into the bullet points.\n"
        "5. CRITICAL CONSTRAINT: Do NOT fabricate or invent any skills, metrics, or experiences "
        "not present in the original bullets. Only reorder, reframe, and emphasize what already exists. "
        "If the candidate lacks a skill, do NOT add it. The new headline must stay within the "
        "candidate's actual domain of expertise (as shown by the work experience below) — adapt "
        "wording and emphasis to the JD, do not claim an unrelated profession.\n"
        "6. Do NOT change company names, dates, locations, or the role titles inside each past "
        "work experience entry — only the headline (item 1), profile text, and bullet wording "
        "change.\n"
        "7. " + _HUMAN_LANGUAGE_RULES + "\n\n"
        "Here is the candidate's current professional headline:\n{title}\n\n"
        "Here is the candidate's current profile summary:\n{summary}\n\n"
        "Here are the candidate's work experience entries with their original bullet points:\n{jobs_summary}\n\n"
        "Here are the core requirements of the job:\n{requirements}\n\n"
        "Here is the full original job description, to read the exact job title from:\n{jd_text}"
    )
    chain = prompt | tailor_llm
    tailored: TailoredCV = chain.invoke({
        "requirements": requirements,
        "jd_text": jd_text,
        "title": data["title"],
        "summary": data["summary"],
        "jobs_summary": jobs_summary,
        "country": country_name,
    })

    data["title"] = _strip_dashes(tailored.title)
    data["summary"] = _strip_dashes(tailored.profile)
    for i, job in enumerate(data["experience"]):
        if i < len(tailored.experience) and tailored.experience[i].bullets:
            job["bullets"] = [_strip_dashes(b) for b in tailored.experience[i].bullets]

    return render_cv_pdf(data, country_slug)

def reframe_cv(state: AgentState):
    """Tailors headline + profile + bullets to the JD and renders the final CV PDF."""
    pdf_bytes = _tailor_and_render_cv(
        state["extracted_requirements"], state["jd_text"], state["base_cv"], state["country"]
    )
    return {"optimized_cv": pdf_bytes}

_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*\n|\n?```\s*$", re.MULTILINE)

def _strip_code_fences(text: str) -> str:
    """Defensively remove any ``` fences the model wraps around HTML output."""
    return _CODE_FENCE_RE.sub("", text.strip()).strip()

_DASH_CHARS_RE = re.compile(r"\s*[–—]\s*")
_DOUBLE_COMMA_RE = re.compile(r",\s*,")

def _strip_dashes(text: str) -> str:
    """Belt-and-braces backstop for the 'no em/en dash' prompt rule — an LLM
    occasionally slips one in despite the instruction, so every piece of
    generated prose is swept here too before it reaches the rendered
    document. Collapses a dash into a comma rather than deleting it, so the
    surrounding sentence still reads naturally."""
    cleaned = _DASH_CHARS_RE.sub(", ", text)
    return _DOUBLE_COMMA_RE.sub(",", cleaned)

def _candidate_facts(base_cv_md: str) -> str:
    """Builds the single authoritative fact sheet the cover letter LLM is
    allowed to draw on. The reference letter alone is not a safe source of
    truth (it's prose from one past, unrelated application and can drift),
    so languages/education/certs/publications/experience are pulled fresh
    from cv.md every time — the same source of truth the CV uses."""
    data = parse_base_cv(base_cv_md)
    lines = [f"Languages: " + "; ".join(f"{name} ({level})" for name, level in data["languages"])]
    lines.append("Education: " + "; ".join(f"{e['degree']} at {e['institution']}" for e in data["education"]))
    if data["certificates"]:
        lines.append("Certifications: " + "; ".join(c[0] for c in data["certificates"]))
    if data["publications"]:
        lines.append("Publications: " + "; ".join(p["title"] for p in data["publications"]))
    lines.append("Work experience (company, role, bullets):")
    for job in data["experience"]:
        lines.append(f"- {job['role']} at {job['company']}:")
        for b in job["bullets"]:
            lines.append(f"  - {b}")
    return "\n".join(lines)

# =====================================================================
# Cover letter content — structured output + deterministic HTML assembly,
# same pattern as the CV's TailoredCV/render_cv_html split above. This
# used to be one LLM call asked to regenerate the ENTIRE HTML document
# (header, contact-row, CSS, date placeholder — none of which can
# legitimately change) on every single request, which wasted a large
# share of generation time re-typing boilerplate and was the dominant
# cost in the common case (no condense retry needed). Now the model only
# writes the handful of fields that actually vary; the header,
# contact-row, date placeholder, closing/signature, and all CSS are
# copied byte-for-byte from the per-country template in
# _assemble_cover_letter_html below — faster (far fewer output tokens)
# AND more reliable (zero chance of the model drifting from the
# reference's structure/CSS, since it never touches them at all).
# =====================================================================
class CoverLetterContent(BaseModel):
    company: str = Field(description="The hiring company's name, read from the job description below, never the reference letter. Use 'the company' if the JD never states one.")
    role_title: str = Field(description="The exact job title stated in the job description.")
    team_or_department: Optional[str] = Field(default=None, description="Team or department name ONLY if the JD explicitly states one, otherwise omit/null.")
    requisition: Optional[str] = Field(default=None, description="Requisition/job ID ONLY if the JD explicitly states one, otherwise omit/null.")
    paragraphs: list[str] = Field(description="4 to 5 complete body paragraphs, each 3 to 4 full sentences, in reading order, with no salutation line before them. Wrap a key metric, number, or tool name in **double asterisks** where natural, matching the reference letter's use of bold emphasis, but don't overuse it.")

cl_content_llm = llm.with_structured_output(CoverLetterContent)

_CL_COMPANY_RE = re.compile(r'(<div class="company">)(.*?)(</div>)', re.DOTALL)
_CL_ROLE_LINE_RE = re.compile(r'(<div class="role-line">)(.*?)(</div>)', re.DOTALL)
_CL_RE_LINE_RE = re.compile(r'(<div class="re-line">)(.*?)(</div>)', re.DOTALL)
_CL_BODY_TEXT_RE = re.compile(r'(<div class="body-text">)(.*?)(\n\s*</div>\s*\n\s*<!-- CLOSING)', re.DOTALL)
_CL_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")

def _render_cl_paragraph(paragraph: str) -> str:
    """Escapes the model's plain-text paragraph first, THEN converts
    **bold** markers to <strong> — so nothing the model writes can ever
    inject real markup, only this literal emphasis syntax."""
    escaped = html_lib.escape(paragraph.strip())
    return _CL_BOLD_RE.sub(r"<strong>\1</strong>", escaped)

def _assemble_cover_letter_html(base_cl_html: str, content: CoverLetterContent, country_name: str) -> str:
    # Plain commas, not em dashes, as separators here — see the matching
    # note in render_cv_html above.
    role_line = f"Hiring Team, {_esc(content.role_title)}, {_esc(country_name)}"
    re_line = f"Re: {_esc(content.role_title)}"
    if content.team_or_department:
        re_line += f", {_esc(content.team_or_department)}"
    if content.requisition:
        re_line += f" (Req. #{_esc(content.requisition)})"
    body_html = "\n\n    ".join(
        f"<p>\n      {_render_cl_paragraph(p)}\n    </p>" for p in content.paragraphs
    )

    html = base_cl_html
    html = _CL_COMPANY_RE.sub(lambda m: m.group(1) + _esc(content.company) + m.group(3), html, count=1)
    html = _CL_ROLE_LINE_RE.sub(lambda m: m.group(1) + role_line + m.group(3), html, count=1)
    html = _CL_RE_LINE_RE.sub(lambda m: m.group(1) + re_line + m.group(3), html, count=1)
    html = _CL_BODY_TEXT_RE.sub(lambda m: m.group(1) + "\n\n    " + body_html + "\n\n  " + m.group(3), html, count=1)
    return html

def write_cover_letter(state: AgentState):
    """Generates a tailored, human-sounding cover letter's CONTENT based
    on the JD, then assembles it into the final HTML deterministically."""
    country_slug = canonical_country_slug(state["country"])
    country_name = country_display_name(country_slug)
    # Static instructions + the reference letter (identical every request,
    # same template file) first, JD-derived requirements last — same
    # prefix-caching rationale as the CV tailoring prompt above.
    prompt = PromptTemplate.from_template(
        "You are writing the BODY of a highly targeted cover letter for a job posting in "
        "{country}. Your goal is to produce content that feels genuinely written by a "
        "thoughtful, motivated candidate and not by an AI, and that meets the world-class "
        "professional writing standard a top local recruiter in {country} would expect.\n\n"
        "Your task:\n"
        "1. Tailor the content completely to the job requirements given below.\n"
        "2. Write 4 to 5 well-developed paragraphs (not 2 to 3 short ones). Each paragraph "
        "should be 3 to 4 full sentences. The letter must read as substantial and complete, "
        "comfortably filling most of one page when rendered, with enough margin to reliably "
        "fit on exactly ONE page - never let it run short and sparse, and never let it run "
        "long enough to overflow past one page. There is NO salutation line ('Dear Hiring "
        "Manager' etc.) - the paragraphs stand alone.\n"
        "3. Read the company name, exact role title, requisition number (only if the JD "
        "states one), and team/department (only if the JD states one) from the full "
        "original job description below, never from the reference letter - its company "
        "and role are from a DIFFERENT, unrelated past application.\n"
        "4. " + _HUMAN_LANGUAGE_RULES + "\n"
        "   - Write like a real person who genuinely wants this specific job.\n"
        "   - Be concrete: reference multiple real achievements from the candidate facts below "
        "that map to this role, with specifics (numbers, tools, outcomes).\n"
        "5. ZERO-HALLUCINATION RULE, highest priority, overrides every other instruction: "
        "the ONLY facts about the candidate you may state (companies, roles, metrics, degrees, "
        "certifications, publications, and critically LANGUAGES) are the ones listed verbatim "
        "in 'Verified candidate facts' below. Do NOT infer, assume, or add anything not listed "
        "there, even if it seems plausible or the JD is written in a different language. In "
        "particular, the candidate's languages are EXACTLY as listed in 'Verified candidate "
        "facts' - do NOT claim fluency, proficiency, or any skill in any language unless it "
        "literally appears in that list. The reference letter is for TONE only, never facts - "
        "if it contains any fact not present in 'Verified candidate facts' (it may, since it's "
        "from a different past application), do not reuse that fact.\n"
        "6. LOCAL TONE: {country_note}\n\n"
        "Here is the reference cover letter, for TONE only (its HTML/CSS and company/role "
        "are handled separately and are unrelated to this job):\n{base_cl}\n\n"
        "Verified candidate facts (the ONLY facts you may state about the candidate):\n"
        "{candidate_facts}\n\n"
        "Here are the core requirements of the job:\n{requirements}\n\n"
        "Here is the full original job description, to read the exact company name, role "
        "title, and requisition number (if any) from:\n{jd_text}"
    )
    chain = prompt | cl_content_llm
    content: CoverLetterContent = chain.invoke({
        "requirements": state["extracted_requirements"],
        "base_cl": state["base_cl"],
        "jd_text": state["jd_text"],
        "candidate_facts": _candidate_facts(state["base_cv"]),
        "country": country_name,
        "country_note": _country_cl_guidance(country_slug),
    })
    content.company = _strip_dashes(content.company)
    content.role_title = _strip_dashes(content.role_title)
    if content.team_or_department:
        content.team_or_department = _strip_dashes(content.team_or_department)
    content.paragraphs = [_strip_dashes(p) for p in content.paragraphs]
    html = _assemble_cover_letter_html(state["base_cl"], content, country_name)
    # {{TODAY}} is already baked into every template's date div verbatim —
    # nothing to substitute here. The cached result (see process_cover_letter)
    # gets today's actual date filled in fresh on every call, cached or not.
    return {"optimized_cl": html}

# Graphs are pure wiring with no per-request state — compiling them on
# every call (as before) is wasted work. Build each one once at import
# time and reuse it for every request.
_cv_workflow = StateGraph(AgentState)
_cv_workflow.add_node("extract", extract_requirements)
_cv_workflow.add_node("reframe", reframe_cv)
_cv_workflow.set_entry_point("extract")
_cv_workflow.add_edge("extract", "reframe")
_cv_workflow.add_edge("reframe", END)
_cv_app = _cv_workflow.compile()

_cl_workflow = StateGraph(AgentState)
_cl_workflow.add_node("extract", extract_requirements)
_cl_workflow.add_node("write_cl", write_cover_letter)
_cl_workflow.set_entry_point("extract")
_cl_workflow.add_edge("extract", "write_cl")
_cl_workflow.add_edge("write_cl", END)
_cl_app = _cl_workflow.compile()

@lru_cache(maxsize=64)
def _process_cv_cached(jd_text: str, base_cv: str, country: str) -> bytes:
    """Full CV pipeline is deterministic (temperature=0) for a given JD +
    base CV + country, both LLM calls included. A repeat JD — a retry, or the
    same posting run again later — returns instantly with zero LLM calls."""
    result = _cv_app.invoke({
        "jd_text": jd_text,
        "country": country,
        "base_cv": base_cv,
        "base_cl": None,
        "extracted_requirements": "",
        "optimized_cv": None,
        "optimized_cl": None
    })
    return result["optimized_cv"]

def process_cv(jd_text: str, base_cv: str, country: str = "germany") -> bytes:
    return _process_cv_cached(jd_text, base_cv, country)

@lru_cache(maxsize=64)
def _process_cl_cached(jd_text: str, base_cl: str, base_cv: str, country: str) -> str:
    """Same caching as the CV pipeline. Returns HTML with the {{TODAY}}
    placeholder still literal — date substitution happens after the cache
    lookup so cached results never carry a stale date."""
    result = _cl_app.invoke({
        "jd_text": jd_text,
        "country": country,
        "base_cv": base_cv,
        "base_cl": base_cl,
        "extracted_requirements": "",
        "optimized_cv": None,
        "optimized_cl": ""
    })
    return result["optimized_cl"]

def process_cover_letter(jd_text: str, base_cl: str, base_cv: str, country: str = "germany") -> str:
    html = _process_cl_cached(jd_text, base_cl, base_cv, country)
    today = datetime.now().strftime("%B %d, %Y")
    # Match {{TODAY}} as instructed, but also tolerate a stray single-brace
    # {TODAY} the model sometimes writes instead — a literal placeholder of
    # either shape must never reach the rendered PDF.
    return re.sub(r"\{{1,2}\s*TODAY\s*\}{1,2}", today, html, flags=re.IGNORECASE)

# =====================================================================
# One-page enforcement for the cover letter. write_cover_letter's prompt
# already asks the model for exactly one page, but that's a request, not
# a guarantee — longer JDs/requirement lists can still push it over. This
# renders, checks the ACTUAL page count, and if it overflows, asks the
# model to condense the existing HTML (not regenerate from scratch, so
# facts/structure/CSS can't drift) and retries, same conservative
# shrink-and-check pattern render_cv_pdf already uses for the CV side.
# =====================================================================
_CONDENSE_CL_PROMPT = PromptTemplate.from_template(
    "The HTML cover letter below renders to MORE THAN ONE PAGE, which is not allowed "
    "— it must fit on EXACTLY one page. Shorten it by tightening wording and trimming "
    "the least essential sentences from the body paragraphs. Do NOT remove any "
    "paragraph entirely, do NOT change any fact, company name, role title, date, or "
    "the HTML structure/CSS/classes/contact-row — only make the existing paragraphs "
    "noticeably shorter. Output ONLY the complete revised HTML, no commentary, no "
    "code fences.\n\nCurrent HTML:\n{html}"
)
_condense_cl_chain = _CONDENSE_CL_PROMPT | llm

# The prompt's "fill most of a page" instruction (see write_cover_letter)
# means the first draft lands close to the one-page edge fairly often,
# and previously ANY overflow — even by a line or two — fell straight
# through to the condense LLM call above, which is a full network round
# trip on the *same* model the letter was written with. That was the
# actual latency source users were seeing (tens of seconds, not the
# few-second target). A few points of CSS shrink — same font-scale idea
# render_cv_pdf already uses for the CV — reclaims that margin for free,
# CPU-only, with no visible quality loss at these small scales, so the
# slow condense path only runs when content is genuinely too long, not
# on every slightly-over-budget letter.
_MECHANICAL_SHRINK_SCALES = (1.0, 0.94, 0.88)

def _inject_shrink_css(html: str, scale: float) -> str:
    """Appends a CSS override block (cascades after the LLM's own
    <style>, same selectors) that proportionally shrinks font sizes,
    line-heights, and spacing — never touches content, structure, or
    class names, so it's safe to apply to whatever HTML the model wrote
    as long as it followed the reference template's class names."""
    css = f"""<style>
      @page {{ margin: {0.45 * scale:.3f}in; }}
      body {{ font-size: {11.5 * scale:.2f}px; line-height: {1.65 * scale:.3f}; }}
      .header h1 {{ font-size: {26 * scale:.1f}px; margin-bottom: {6 * scale:.1f}px; }}
      .header-gradient {{ margin-bottom: {10 * scale:.1f}px; }}
      .letter-meta {{ margin-top: {16 * scale:.1f}px; margin-bottom: {20 * scale:.1f}px; }}
      .body-text p {{ font-size: {11.5 * scale:.2f}px; line-height: {1.7 * scale:.3f}; margin-bottom: {14 * scale:.1f}px; }}
      .closing {{ margin-top: {24 * scale:.1f}px; }}
    </style>"""
    if "</head>" in html:
        return html.replace("</head>", css + "</head>", 1)
    return css + html

def _best_mechanical_fit(html: str) -> tuple[bytes, bool]:
    """Tries progressively smaller (but still clearly readable) CSS
    scales and returns the first that fits one page, or the smallest
    attempt's PDF if none do — mirrors render_cv_pdf's early-exit at the
    largest fitting scale."""
    last_pdf = None
    for scale in _MECHANICAL_SHRINK_SCALES:
        pdf_bytes = html_to_pdf_bytes(_inject_shrink_css(html, scale))
        last_pdf = pdf_bytes
        if _pdf_page_count(pdf_bytes) <= 1:
            return pdf_bytes, True
    return last_pdf, False

def render_cover_letter_pdf(html: str, max_attempts: int = 3) -> bytes:
    current_html = html
    last_pdf = None
    for attempt in range(max_attempts):
        pdf_bytes, fits = _best_mechanical_fit(current_html)
        last_pdf = pdf_bytes
        if fits:
            return pdf_bytes
        if attempt < max_attempts - 1:
            current_html = _strip_code_fences(_condense_cl_chain.invoke({"html": current_html}).content)
    return last_pdf

# =====================================================================
# Fixed CV PDF template — mirrors cv-sayam-kumar-german.pdf's exact
# layout (header, section rules, entry structure, bolded metrics) so
# every generated CV matches it regardless of what the LLM wrote.
# =====================================================================

_METRIC_RE = re.compile(r"(\d+(?:\.\d+)?%|\d+K\+|\d+\+)")

def _highlight_metrics(text: str) -> str:
    escaped = html_lib.escape(text)
    return _METRIC_RE.sub(r"<strong>\1</strong>", escaped)

def _esc(text: str) -> str:
    return html_lib.escape(text or "")

# A country's cv_<slug>.md opts into a headshot purely by declaring a
# "Photo" contact field naming a file in this same directory (see
# render_cv_html's personal_parts/photo_html block) — no other country
# currently does, so this stays dormant for all of them.
_TEMPLATES_CV_DIR = os.path.join(os.path.dirname(__file__), "templates", "cv")

@lru_cache(maxsize=16)
def _photo_data_uri(filename: str) -> str:
    """Reads the named photo once and returns it as a data: URI so xhtml2pdf
    can embed it directly with no filesystem/relative-path dependency at
    render time. Missing file degrades to no photo rather than a crash."""
    path = os.path.join(_TEMPLATES_CV_DIR, filename)
    if not os.path.isfile(path):
        return ""
    mime = mimetypes.guess_type(filename)[0] or "image/jpeg"
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{encoded}"

def render_cv_html(data: dict, scale: float = 1.0, country: str = "germany") -> str:
    accent = country_accent(canonical_country_slug(country))

    def pt(base: float) -> str:
        return f"{round(base * scale, 2)}pt"

    def px(base: float) -> str:
        return f"{round(base * scale, 2)}px"

    contact = data["contact"]
    contact_parts = []
    if contact.get("phone"):
        contact_parts.append(_esc(contact["phone"]))
    if contact.get("email"):
        contact_parts.append(_esc(contact["email"]))
    if contact.get("linkedin"):
        contact_parts.append(_esc(_clean_url(contact["linkedin"])))
    if contact.get("portfolio"):
        contact_parts.append(_esc(_clean_url(contact["portfolio"])))
    if contact.get("location"):
        contact_parts.append(_esc(contact["location"]))
    contact_line = " | ".join(contact_parts)

    # Nationality/visa line and the headshot photo are purely opt-in, driven
    # by whether the source cv_<country>.md declares a "Photo"/"Nationality"
    # contact field — no country name is ever checked here. This is what
    # keeps Germany's reference-format extras (photo, visa status) from
    # leaking into any other country's CV: a country simply doesn't define
    # those fields and nothing renders.
    personal_parts = []
    if contact.get("nationality"):
        personal_parts.append(f"Nationality: {_esc(contact['nationality'])}")
    if contact.get("visa"):
        personal_parts.append(_esc(contact["visa"]))
    personal_line = " | ".join(personal_parts)

    photo_html = ""
    if contact.get("photo"):
        photo_uri = _photo_data_uri(contact["photo"])
        if photo_uri:
            photo_html = f'<img class="photo" src="{photo_uri}">'

    personal_line_html = f'<div class="personal-line">{personal_line}</div>' if personal_line else ""
    header_text_html = f"""<div class="name">{_esc(data['name'])}</div>
        <div class="title">{_esc(data['title'])}</div>
        <div class="contact">{contact_line}</div>
        {personal_line_html}"""

    # xhtml2pdf (pisa) implements no `float`/`object-fit` — a side-by-side
    # photo has to be a table, not CSS float, or it gets pushed onto its
    # own line and blows the CV past one page. Countries without a photo
    # skip the table entirely and keep the plain stacked header.
    if photo_html:
        header_html = f"""<table class="header-table"><tr>
            <td class="header-left">{header_text_html}</td>
            <td class="header-photo-cell">{photo_html}</td>
        </tr></table>"""
    else:
        header_html = header_text_html

    experience_html = ""
    for job in data["experience"]:
        bullets_html = "".join(f"<li>{_highlight_metrics(b)}</li>" for b in job["bullets"])
        experience_html += f"""
        <div class="entry-meta">{_esc(job['location']).upper()} &middot; {_esc(job['dates']).upper()}</div>
        <div class="role">{_esc(job['role'])}</div>
        <div class="company">{_esc(job['company'])}</div>
        <ul class="bullets">{bullets_html}</ul>
        """

    education_html = ""
    for edu in data["education"]:
        education_html += f"""
        <div class="entry-meta">{_esc(edu['location']).upper()} &middot; {_esc(edu['dates']).upper()}</div>
        <div class="role">{_esc(edu['degree'])}</div>
        <div class="institution">{_esc(edu['institution'])}</div>
        """

    skills_html = "".join(
        f'<p class="skill-line"><strong>{_esc(cat)}:</strong> {_esc(items)}</p>'
        for cat, items in data["skills"].items()
    )

    # Plain commas, not em dashes, as separators here — the whole document
    # (template-assembled parts included, not just LLM prose) must contain
    # zero em/en dash characters.
    lang_html = "&nbsp;&nbsp;&nbsp;&nbsp;".join(
        f"<strong>{_esc(name)}</strong>, {_esc(level)}" for name, level in data["languages"]
    )

    certs_html = "".join(
        f"<li><strong>{_esc(name)}</strong>, {_esc(org)}</li>" for name, org in data["certificates"]
    )

    pubs_html = "".join(
        f"<li><strong>{_esc(p['title'])}</strong>, {_esc(p['venue'])}</li>" for p in data["publications"]
    )

    optional_sections = ""
    if data["languages"]:
        optional_sections += f'<div class="section-title">LANGUAGES</div><p class="lang-line">{lang_html}</p>'
    if data["certificates"]:
        optional_sections += f'<div class="section-title">CERTIFICATES &amp; COURSES</div><ul class="plain-list">{certs_html}</ul>'
    if data["publications"]:
        optional_sections += f'<div class="section-title">PUBLICATIONS</div><ul class="plain-list">{pubs_html}</ul>'

    return f"""<html><head><style>
        @page {{ size: A4; margin: {px(10)} {px(28)}; }}
        body {{ font-family: Helvetica, Arial, sans-serif; color: #1a1a1a; font-size: {pt(9.5)}; }}
        .header-table {{ width: 100%; margin-bottom: 0px; }}
        .header-left {{ vertical-align: top; }}
        .header-photo-cell {{ width: {px(60)}; text-align: right; vertical-align: top; }}
        .photo {{ width: {px(56)}; height: {px(56)}; border-radius: 3px; }}
        .name {{ font-size: {pt(20)}; font-weight: bold; color: {accent}; margin-bottom: 1px; }}
        .title {{ font-size: {pt(11)}; font-weight: bold; color: #444; margin-bottom: 2px; }}
        .contact {{ font-size: {pt(8)}; color: #555; margin-bottom: {px(1)}; }}
        .personal-line {{ font-size: {pt(8)}; color: #555; margin-bottom: {px(5)}; }}
        .section-title {{
            font-size: {pt(9.5)}; font-weight: bold; letter-spacing: 0.5px; color: {accent};
            border-bottom: 1.5px solid {accent}; padding-bottom: 1px;
            margin-top: {px(6)}; margin-bottom: {px(3)};
            -pdf-keep-with-next: true;
        }}
        .summary {{ font-size: {pt(9)}; line-height: 1.25; margin-bottom: 1px; }}
        .entry-meta {{ font-size: {pt(7.5)}; color: #777; margin-top: {px(3)}; }}
        .role {{ font-size: {pt(9.5)}; font-weight: bold; margin-top: 0px; }}
        .company {{ font-size: {pt(9.5)}; font-weight: bold; color: #333; margin-bottom: 1px; }}
        .institution {{ font-size: {pt(9)}; color: #333; margin-bottom: 1px; }}
        ul.bullets {{ margin: 1px 0 1px 16px; padding: 0; }}
        ul.bullets li {{ font-size: {pt(8.5)}; line-height: 1.2; margin-bottom: 0px; }}
        .skill-line {{ font-size: {pt(8.5)}; line-height: 1.25; margin: 0px; }}
        .lang-line {{ font-size: {pt(8.5)}; margin: 0px; }}
        ul.plain-list {{ margin: 1px 0 1px 16px; padding: 0; }}
        ul.plain-list li {{ font-size: {pt(8.5)}; line-height: 1.2; margin-bottom: 0px; }}
    </style></head>
    <body>
        {header_html}

        <div class="section-title">PROFILE</div>
        <p class="summary">{_esc(data['summary'])}</p>

        <div class="section-title">EXPERIENCE</div>
        {experience_html}

        <div class="section-title">EDUCATION</div>
        {education_html}

        <div class="section-title">SKILLS</div>
        {skills_html}

        {optional_sections}
    </body></html>"""

def _pdf_page_count(pdf_bytes: bytes) -> int:
    return len(PdfReader(BytesIO(pdf_bytes)).pages)

def render_cv_pdf(data: dict, country: str = "germany") -> bytes:
    """Render the CV, auto-shrinking fonts/spacing until it fits on one
    page. The CV must always be exactly one page — tailored bullets can
    run longer than the reference text, so a fixed font size alone
    cannot guarantee this every time.
    """
    last_pdf_bytes = None
    for scale in (1.0, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65):
        pdf_bytes = html_to_pdf_bytes(render_cv_html(data, scale=scale, country=country))
        last_pdf_bytes = pdf_bytes
        if _pdf_page_count(pdf_bytes) <= 1:
            return pdf_bytes
    return last_pdf_bytes