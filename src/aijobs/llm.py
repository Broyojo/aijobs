"""Model-based job classification: is this an AI job, what kind, and which topics.

Used for the roles the keyword rules in classify.py cannot settle. Each call sends one
posting to a small Claude model and gets back a structured verdict.
"""

from __future__ import annotations

import hashlib
import json
import re

import anthropic

MODEL = "claude-haiku-5-5"
DESCRIPTION_CHARS = 3000  # the model sees the start of the role text, not the whole posting

KINDS = ["research", "ml_engineering", "ml_infrastructure", "applied_ai", "data_science", "not_ai"]
TOPICS = [
    "llms", "agents", "reinforcement_learning", "training", "inference", "evals", "safety_alignment",
    "interpretability", "robotics", "computer_vision", "speech_audio", "recommendation_search",
    "ai_for_science", "ml_infrastructure", "ai_hardware", "data", "quant_finance", "generative_media",
]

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

Also give the kind of role (use "not_ai" when ai_job is false): "research" for research scientists, researchers and applied scientists; "ml_engineering" for engineers who train, evaluate or ship models; "ml_infrastructure" for training and inference platforms and performance; "applied_ai" for engineers building agents and LLM applications; "data_science" for data scientists and quantitative researchers.

List only the topics that are central to the role: usually one or two, at most three, and an empty list when none clearly apply. Do not add a topic because a word appears once."""

SCHEMA = {
    "type": "object",
    "properties": {
        "ai_job": {"type": "boolean"},
        "kind": {"type": "string", "enum": KINDS},
        "topics": {"type": "array", "items": {"type": "string", "enum": TOPICS}},
    },
    "required": ["ai_job", "kind", "topics"],
    "additionalProperties": False,
}

# Changes whenever the instructions or answer format change, so stored verdicts can be told apart.
PROMPT_VERSION = hashlib.sha256((SYSTEM + json.dumps(SCHEMA, sort_keys=True)).encode()).hexdigest()[:10]

_ROLE_START = re.compile(r"about the role|the role|what you.ll do|responsibilit|in this role|you will|job summary|description:", re.I)


def role_text(description: str) -> str:
    """The part of a posting that describes the role, skipping leading company boilerplate."""
    match = _ROLE_START.search(description)
    start = match.start() if match and match.start() < max(0, len(description) - 400) else 0
    return description[start : start + DESCRIPTION_CHARS]


def request_params(company: str, group: str, title: str, description: str) -> dict:
    """The Messages API request for one posting (used directly and in batches)."""
    return {
        "model": MODEL,
        "max_tokens": 300,
        "thinking": {"type": "disabled"},
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        # The instructions are identical on every call, so they are cached and billed at a tenth of the input rate.
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": f"Company: {company} ({group})\nTitle: {title}\n\nPosting:\n{role_text(description)}"}],
    }


def parse(message: anthropic.types.Message) -> dict:
    """Turn a response into {"ai_job", "kind", "topics"} plus token counts."""
    if message.stop_reason != "end_turn":
        raise ValueError(f"classification stopped early: {message.stop_reason}")
    verdict = json.loads(next(b.text for b in message.content if b.type == "text"))
    usage = message.usage
    verdict["input_tokens"] = usage.input_tokens
    verdict["cached_tokens"] = (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    verdict["output_tokens"] = usage.output_tokens
    return verdict


def classify(client: anthropic.Anthropic, company: str, group: str, title: str, description: str) -> dict:
    """Classify one posting now."""
    return parse(client.messages.create(**request_params(company, group, title, description)))
