"""Decide whether a job is an AI role, and which kind.

Tuned for recall: a role is kept when its title names AI work, when it is a
technical role at an AI-native company, or when it is a technical role whose
description is substantially about machine learning. Non-technical roles
(sales, recruiting, legal, facilities and so on) are dropped even at AI labs.
"""

from __future__ import annotations

import re

AI_NATIVE_GROUPS = {"Frontier labs", "Neolabs", "RL environments & data", "Applied AI", "Safety & nonprofits"}

_RESEARCH = re.compile(r"research|\bscientist|member of technical staff|\bMTS\b|post-?doc|fellow\b|resident\b", re.I)
_NOT_RESEARCH = re.compile(
    r"user research|ux research|market research|research (coordinator|operations|program manager|recruit|admin)"
    r"|clinical research|research assistant, (hr|people)|data scientist",
    re.I,
)
_AI_TITLE = re.compile(
    r"machine learning|\bML\b|\bMLE\b|\bAI\b|A\.I\.|\bAGI\b|deep learning|\bLLMs?\b|gen(erative)? ?AI|reinforcement learning|\bRL\b"
    r"|computer vision|\bNLP\b|natural language|perception|interpretab|alignment|foundation model|world model"
    r"|inference|model (training|serving|optimization|quality|behavior|evaluation)|training (infra|platform|systems)"
    r"|pretraining|post-?training|fine-?tuning|autonomy|robot learning|speech (recognition|synthesis|model)"
    r"|recommendation|ranking|\bevals?\b|agentic|\bagents?\b|neural|diffusion|multimodal|data scien|applied scien"
    r"|quantitative research|quant research|prompt engineer|\bGPU\b|\bCUDA\b|accelerat(or|ed) (comput|ML)",
    re.I,
)
_TECHNICAL = re.compile(
    r"engineer|scientist|research|developer|architect|programmer|technical staff|\bMTS\b|\bSWE\b|\bSDE\b|\bSRE\b"
    r"|quant|data analyst|technical (lead|program|product)|tech lead|\bintern\b|fellow\b|resident\b|statistician|trader",
    re.I,
)
_NON_TECHNICAL = re.compile(
    r"recruit|sourcer|talent|sales|account (exec|manager|director)|marketing|counsel|legal|paralegal|attorney"
    r"|financ|accountant|accounting|payroll|\bHR\b|people (partner|operations|ops)|executive assistant|office manager"
    r"|facilit|technician|warehouse|driver|customer (support|success|service|experience)|communications|\bPR\b|events?\b"
    r"|procurement|buyer|sourcing|\btax\b|treasury|workplace|receptionist|chef|supply chain|logistics|real estate"
    r"|business development|partnerships?|partner manager|revenue|go-to-market|\bGTM\b|content|copywriter|editor"
    r"|designer|brand|social media|community|program manager|project manager|chief of staff|operations (manager|associate|lead|specialist)"
    r"|compliance|auditor|security officer|physical security|investigator|policy (manager|lead|analyst)|public policy"
    r"|trainer|tutor|annotator|rater|data (labeler|associate|collection)|administrative|coordinator",
    re.I,
)
_HARDWARE = re.compile(
    r"mechanical|electrical|\bRF\b|optic|firmware|\bASIC\b|silicon|\bRTL\b|physical design|\bPCB\b|manufactur|propulsion"
    r"|avionics|structur|thermal|mechatron|welder|machinist|test engineer|hardware|\bDFT\b|verification engineer|analog"
    r"|civil|construction|data center|datacenter|\bDC\b|facilities|network engineer|\bIT\b (support|engineer)|supply|quality engineer",
    re.I,
)
_DESCRIPTION_TERMS = re.compile(
    "|".join(
        f"(?P<t{i}>{pattern})"
        for i, pattern in enumerate((
            r"machine learning",
            r"deep learning",
            r"\bLLMs?\b|large language model",
            r"neural network",
            r"reinforcement learning",
            r"\bPyTorch\b|\bTensorFlow\b|\bJAX\b",
            r"train(?:ing)? (?:large|deep|ML|AI|foundation|frontier|our)? ?models|model training",
            r"foundation model|frontier model",
            r"generative AI|\bGenAI\b",
            r"computer vision",
            r"natural language processing|\bNLP\b",
            r"fine-?tun",
            r"transformer",
            r"diffusion model",
            r"AI (?:research|safety|alignment|agents?|systems?|models?)",
            r"\bML (?:models?|systems?|infrastructure|platform|engineer|research)",
            r"model evaluation|\bevals\b",
            r"interpretability",
            r"recommend(?:er|ation) (?:system|model)",
            r"\bGPUs?\b",
        ))
    ),
    re.I,
)

FAMILIES = ["Research", "ML engineering", "AI-related engineering", "Data science"]


def description_score(description: str, enough: int = 5) -> int:
    """Number of distinct machine-learning terms the description uses, counted up to `enough`."""
    seen: set[str] = set()
    for match in _DESCRIPTION_TERMS.finditer(description):
        seen.add(match.lastgroup)
        if len(seen) >= enough:
            break
    return len(seen)


def classify(title: str, description: str, group: str | None) -> str | None:
    """Return the AI role family for a job, or None when it is not an AI role."""
    is_research = bool(_RESEARCH.search(title)) and not _NOT_RESEARCH.search(title)
    ai_title = bool(_AI_TITLE.search(title))
    technical = bool(_TECHNICAL.search(title))
    # A non-technical title is out unless it is explicitly an engineering or research job.
    if _NON_TECHNICAL.search(title) and not re.search(r"\bengineer\b|scientist|researcher", title, re.I):
        return None
    if not technical and not ai_title:
        return None
    hardware = bool(_HARDWARE.search(title)) and not ai_title and not is_research
    score = description_score(description)
    ai_native = group in AI_NATIVE_GROUPS

    if (ai_title or is_research) and (technical or score >= 2):
        keep = True
    elif hardware:
        keep = score >= 5
    elif ai_native and technical:
        keep = True
    else:
        keep = technical and score >= 3
    if not keep:
        return None

    if re.search(r"data scien|data analyst|statistician", title, re.I):
        return "Data science"
    if is_research or re.search(r"applied scien|quantitative research|quant research", title, re.I):
        return "Research"
    if ai_title:
        return "ML engineering"
    return "AI-related engineering"


def is_candidate(title: str, description: str, group: str | None) -> bool:
    """Whether a role should be read by the model.

    Deliberately wide: anything the rules would keep, any technical role that mentions
    machine learning at all, and any role whose description is heavy on ML terms. Only roles
    with no such signal are settled by the rules alone.
    """
    if classify(title, description, group):
        return True
    score = description_score(description, enough=3)
    return score >= 3 or (score >= 1 and bool(_TECHNICAL.search(title)))


def title_names_ai_work(title: str) -> bool:
    """A title that explicitly names research or ML work (used when no model verdict exists)."""
    if _NON_TECHNICAL.search(title) and not re.search(r"\bengineer\b|scientist|researcher", title, re.I):
        return False
    is_research = bool(_RESEARCH.search(title)) and not _NOT_RESEARCH.search(title)
    return is_research or (bool(_AI_TITLE.search(title)) and bool(_TECHNICAL.search(title)))
