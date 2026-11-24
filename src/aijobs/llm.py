"""Model-based reading of job postings.

Each call sends one posting to a small Claude model and gets back the same structured record:
whether it is an AI job, what kind, and uniform fields such as seniority, degree, internship
term, eligibility and pay that the job boards do not provide consistently.
"""

from __future__ import annotations

import hashlib
import json
import re

import anthropic

MODEL = "claude-haiku-5-5"
DESCRIPTION_CHARS = 20_000  # the model reads the whole posting; this only trims a few extremely long ones

AI_KINDS = ["research", "ml_engineering", "ml_infrastructure", "applied_ai", "data_science"]
OTHER_KINDS = [
    "software_engineering", "ai_hardware", "hardware_engineering", "customer_engineering",
    "program_product_management", "analytics", "operations", "business", "other_science", "other",
]
KINDS = AI_KINDS + OTHER_KINDS
SENIORITY = ["intern", "new_grad", "mid", "senior", "staff_principal", "manager", "executive", "not_stated"]
EMPLOYMENT = ["full_time", "internship", "fellowship_residency", "contract", "part_time", "not_stated"]
DEGREES = ["not_stated", "bachelors", "masters", "phd"]
SEASONS = ["spring", "summer", "fall", "winter", "not_stated"]
SPONSORSHIP = ["offered", "not_offered", "not_stated"]
ARRANGEMENTS = ["onsite", "hybrid", "remote", "not_stated"]
PAY_PERIODS = ["year", "month", "week", "hour", "not_stated"]
TOPICS = [
    "llms", "agents", "coding_agents", "computer_use", "reinforcement_learning", "training", "inference_performance",
    "evals_benchmarks", "datasets", "ml_platform", "safety_alignment", "interpretability", "ai_security",
    "multimodal", "computer_vision", "speech_audio", "generative_media", "world_models_simulation",
    "robotics", "autonomous_driving", "recommendation_search", "ai_for_science", "formal_methods",
    "ai_hardware", "quantitative_finance", "causal_inference_experimentation",
]
MAX_TOPICS = 2
# Too generic to help a search; dropped from the keywords the model returns.
GENERIC_KEYWORDS = {
    "machine learning", "deep learning", "artificial intelligence", "ai", "ml", "llm", "llms", "genai",
    "generative ai", "large language models", "ai/ml", "software engineering", "data science",
}

SYSTEM = """You decide whether a job posting is an AI job, for a site that lists only AI jobs.

A job is an AI job when the role's own day-to-day work is machine learning: building, training, fine-tuning, evaluating, serving or studying models, or building systems in which a model is the central component.

The test: would this job be essentially the same at a company that does no AI? If yes, it is not an AI job. Judge the work, not the employer.

AI jobs (ai_job = true):
- Research scientists, research engineers and applied scientists working on ML.
- ML engineers; engineers who train, fine-tune, evaluate or deploy models.
- ML infrastructure: training platforms, inference serving and optimization, GPU kernels and compilers for ML workloads, evaluation infrastructure.
- Engineers whose job is building LLM agents or LLM-based applications, including prompt and agent engineering as the main work.
- Agent infrastructure: agent harnesses and runtimes, tool execution and orchestration, memory and context management for agents.
- Environments, sandboxes, simulators, benchmarks and evaluations built to train or measure models and agents, including reinforcement-learning environment engineering.
- Engineers who build the datasets models are trained or evaluated on, and ML platform or MLOps engineers who build training and serving platforms.
- Technical AI safety, alignment, interpretability and AI red-teaming of models.
- Robot learning, learned perception and learned planning.
- Data scientists and quantitative researchers whose main work is building predictive or ML models.
- Internships, residencies and fellowships in any of the above.

Not AI jobs (ai_job = false), even at an AI lab or on a team with AI in its name:
- General software engineering: backend, frontend, full-stack, mobile, internal tools, billing, data pipelines for analytics, developer tooling, release engineering, DevOps, IT, storage, networking, and security roles that are not about attacking or defending models.
- Roles that merely use AI tools at work, or describe the team as "AI-first" or the product as "AI-powered" without the role itself working on models.
- Customer-facing technical roles: solutions architects and solutions, sales, field, customer, support and forward-deployed engineers, even when they build demos or integrations with models for customers.
- Technical program, project and product managers; people who run data-collection or annotation programs; UX researchers; technical writers.
- Hardware, chip design, validation, manufacturing, test, mechanical and electrical engineering; data-center, facilities and operations roles.
- Classical controls, classical motion planning, and validation, test or integration work around robots, sensors and autonomy systems, unless the role trains or evaluates learned models.
- Sales, recruiting, legal, finance, marketing, communications, people operations, supply chain, data labelling and tutoring.
- Science roles in other fields (quantum computing, chemistry, biology, drug design) unless the role's own work is building ML models.

Missing a real AI job is worse than including a borderline one. When a posting describes any hands-on work with models or model-based systems as a real part of the role - building agents, evaluation or safeguard systems for models, model-serving performance, ML features - answer true even if the title is plain "Software Engineer". Answer false only when the posting gives no sign that the role itself works on models; a general engineering, operations or business role stays false however much the company or team is about AI. The excluded kinds of role listed above stay false even when their postings mention models.

Small research labs: when the company type is "Neolabs", a technical role such as Member of Technical Staff, research engineer or software engineer counts as an AI job even if the posting is short or general, unless it clearly describes non-ML work such as IT, facilities, billing or sales engineering. Non-technical roles there are still false.

Then describe the role in the fields below. Use only what the posting says; when it does not say, use "not_stated", 0 or an empty string as the field allows. Do not guess.

- kind: for an AI job, one of "research" (research scientists, researchers and applied scientists), "ml_engineering" (engineers who train, evaluate or ship models, or build the datasets, evaluations and environments for them), "ml_infrastructure" (training and inference platforms and performance), "applied_ai" (engineers building agents and LLM applications), "data_science" (data scientists and quantitative researchers building models). For a role that is not an AI job, the type that says why: "software_engineering" (general software, DevOps, IT, security), "ai_hardware" (chips and accelerators for ML), "hardware_engineering" (other hardware, manufacturing, test, classical robotics), "customer_engineering" (solutions, field, support and forward-deployed engineers), "program_product_management", "analytics", "operations" (data centers, facilities, supply chain, data-collection programs), "business" (sales, marketing, finance, legal, recruiting, communications), "other_science", or "other".
- topics: only the topics central to the role: usually one, at most two; an empty list when none clearly apply. Do not add a topic because a word appears once. Meanings where the name is not enough: "coding_agents" is AI for software engineering and developer tools; "computer_use" is agents that operate browsers or desktops; "training" is pretraining, fine-tuning and post-training of models; "inference_performance" is serving, optimization, compilers and kernels for ML; "datasets" is building training or evaluation data; "ml_platform" is training and serving infrastructure and MLOps; "ai_security" is attacking or defending models; "ai_for_science" includes biology, chemistry, materials and medicine; "formal_methods" is verification, theorem proving and automated reasoning; "ai_hardware" is chips, accelerators and hardware-software co-design for ML; "quantitative_finance" is trading, alpha research, pricing and risk modeling at financial firms; "causal_inference_experimentation" is causal inference, A/B testing and experiment design.
- other_topic: one short topic in lower case, only when the role's main subject is missing from the topics list; otherwise an empty string.
- keywords: up to eight specific technologies, methods, benchmarks or domains the posting names as part of the work or requirements, such as "PyTorch", "JAX", "Kubernetes", "Lean", "diffusion", "RAG", "SWE-bench", "CUDA". Use the posting's own terms; no generic words like "machine learning" or "communication".
- seniority: the level the role is hired at. "intern" for internships and co-ops; "new_grad" for roles aimed at new or recent graduates; "staff_principal" for staff, principal and distinguished levels; "manager" for people managers; "executive" for directors and above.
- employment_type: "internship" includes co-ops; "fellowship_residency" for fixed-term fellow, resident and visiting-researcher programs.
- degree_required: the minimum degree the posting requires, including "currently pursuing a PhD" for internships. degree_preferred: the degree it says is preferred or a plus.
- years_experience_min: the smallest number of years of experience the posting requires; 0 when it gives none.
- term_season and term_year: for internships and fixed-term programs, when the role takes place (for example summer 2027); "not_stated" and 0 otherwise.
- eligibility: one short sentence with any limits on who can apply that a candidate must know before applying, such as a graduation-date window, enrolment requirement, location or citizenship requirement, or clearance; an empty string when there are none.
- visa_sponsorship: whether the posting says the employer will sponsor a work visa.
- work_arrangement: "hybrid" when it requires some days in an office.
- pay_min, pay_max, pay_currency, pay_period: the pay range the posting states for the role, as numbers without symbols (0 when not stated), the three-letter currency code (empty when not stated) and whether the figures are per year, month, week or hour. When several ranges are given for different locations, use the first United States range if there is one.
- summary: one plain sentence, at most 25 words, saying what the person in this role actually does."""

SCHEMA = {
    "type": "object",
    "properties": {
        "ai_job": {"type": "boolean"},
        "kind": {"type": "string", "enum": KINDS},
        "topics": {"type": "array", "items": {"type": "string", "enum": TOPICS}},
        "other_topic": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "seniority": {"type": "string", "enum": SENIORITY},
        "employment_type": {"type": "string", "enum": EMPLOYMENT},
        "degree_required": {"type": "string", "enum": DEGREES},
        "degree_preferred": {"type": "string", "enum": DEGREES},
        "years_experience_min": {"type": "integer"},
        "term_season": {"type": "string", "enum": SEASONS},
        "term_year": {"type": "integer"},
        "eligibility": {"type": "string"},
        "visa_sponsorship": {"type": "string", "enum": SPONSORSHIP},
        "work_arrangement": {"type": "string", "enum": ARRANGEMENTS},
        "pay_min": {"type": "number"},
        "pay_max": {"type": "number"},
        "pay_currency": {"type": "string"},
        "pay_period": {"type": "string", "enum": PAY_PERIODS},
        "summary": {"type": "string"},
    },
    "required": [
        "ai_job", "kind", "topics", "other_topic", "keywords", "seniority", "employment_type", "degree_required", "degree_preferred",
        "years_experience_min", "term_season", "term_year", "eligibility", "visa_sponsorship", "work_arrangement",
        "pay_min", "pay_max", "pay_currency", "pay_period", "summary",
    ],
    "additionalProperties": False,
}

# Changes whenever the instructions, answer format or amount of text sent change, so stored verdicts can be told apart.
PROMPT_VERSION = hashlib.sha256(
    (SYSTEM + json.dumps(SCHEMA, sort_keys=True) + f"chars={DESCRIPTION_CHARS}").encode()
).hexdigest()[:10]

def role_text(description: str) -> str:
    """The posting text sent to the model."""
    return description[:DESCRIPTION_CHARS]


def request_params(company: str, group: str, title: str, description: str) -> dict:
    """The Messages API request for one posting (used directly and in batches)."""
    return {
        "model": MODEL,
        "max_tokens": 900,
        "thinking": {"type": "disabled"},
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        # The instructions are identical on every call, so they are cached and billed at a tenth of the input rate.
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": f"Company: {company} ({group})\nTitle: {title}\n\nPosting:\n{role_text(description)}"}],
    }


def parse(message: anthropic.types.Message) -> dict:
    """Turn a response into the structured record (see SCHEMA) plus token counts."""
    if message.stop_reason != "end_turn":
        raise ValueError(f"classification stopped early: {message.stop_reason}")
    verdict = json.loads(next(b.text for b in message.content if b.type == "text"))
    verdict["topics"] = verdict.get("topics", [])[:MAX_TOPICS]
    # Results from batches submitted before keywords existed have none.
    verdict["keywords"] = [
        k.strip() for k in verdict.get("keywords", []) if k.strip() and k.strip().lower() not in GENERIC_KEYWORDS
    ][:8]
    usage = message.usage
    verdict["input_tokens"] = usage.input_tokens
    verdict["cached_tokens"] = (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    verdict["output_tokens"] = usage.output_tokens
    return verdict


def classify(client: anthropic.Anthropic, company: str, group: str, title: str, description: str) -> dict:
    """Classify one posting now."""
    return parse(client.messages.create(**request_params(company, group, title, description)))


# ---- Pay for postings that state more than one range ----

_PAY_RANGE = re.compile(r"\$\s?\d[\d,]{2,}(?:\.\d+)?[kK]?\s*(?:-|–|—|to|and)\s*\$?\s?\d[\d,]{2,}")

PAY_SYSTEM = """A job posting states more than one pay range, usually for different locations or levels. Pick the one range that applies to this role in the location given.

- When the posting gives a general range and a separate range for named cities or regions, use the named one if the role's location is in it, otherwise the general one.
- When the role lists several locations, prefer the range for the first United States location.
- When ranges differ by level and the title names the level, use that level's range.
- Report base pay only, as numbers without symbols, with the three-letter currency code and whether the figures are per year, month, week or hour.
- Set suspect to true only when the range you are returning itself looks like a typo (for example a top end ten times larger than the other ranges in the posting). A typo in a range you did not pick does not count.
- If you cannot tell which range applies, return zeros and "not_stated"."""

PAY_SCHEMA = {
    "type": "object",
    "properties": {
        "pay_min": {"type": "number"},
        "pay_max": {"type": "number"},
        "pay_currency": {"type": "string"},
        "pay_period": {"type": "string", "enum": PAY_PERIODS},
        "suspect": {"type": "boolean"},
    },
    "required": ["pay_min", "pay_max", "pay_currency", "pay_period", "suspect"],
    "additionalProperties": False,
}


def has_several_pay_ranges(description: str) -> bool:
    return len({re.sub(r"\s", "", m) for m in _PAY_RANGE.findall(description)}) >= 2


def pay_for_location(client: anthropic.Anthropic, title: str, location: str, description: str) -> dict:
    """Which of a posting's several pay ranges applies to this role and location."""
    response = client.messages.create(
        model=MODEL,
        max_tokens=200,
        thinking={"type": "disabled"},
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": PAY_SCHEMA}},
        system=PAY_SYSTEM,
        messages=[{"role": "user", "content": f"Title: {title}\nLocation: {location}\n\nPosting:\n{role_text(description)}"}],
    )
    return json.loads(next(b.text for b in response.content if b.type == "text"))
