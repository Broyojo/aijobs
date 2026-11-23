"""Model-based job classification: is this an AI job, what kind, and which topics.

Used for the roles the keyword rules in classify.py cannot settle. Each call sends one
posting to a small Claude model and gets back a structured verdict.
"""

from __future__ import annotations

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
- Technical AI safety, alignment, interpretability and AI red-teaming of models.
- Robot learning, learned perception and learned planning.
- Data scientists and quantitative researchers whose main work is building predictive or ML models.
- Internships, residencies and fellowships in any of the above.

Not AI jobs (ai_job = false), even at an AI lab or on a team with AI in its name:
- General software engineering: backend, frontend, full-stack, mobile, internal tools, billing, data pipelines for analytics, developer tooling, release engineering, DevOps, IT, storage, networking, and security roles that are not about attacking or defending models.
- Roles that merely use AI tools at work, or describe the team as "AI-first" or the product as "AI-powered" without the role itself working on models.
- Solutions, sales, field, support and forward-deployed engineers; technical program, project and product managers; UX researchers; technical writers.
- Hardware, chip design, validation, manufacturing, test, mechanical and electrical engineering; data-center, facilities and operations roles; classical controls and robotics integration without learning.
- Sales, recruiting, legal, finance, marketing, communications, people operations, supply chain, data labelling and tutoring.
- Science roles in other fields (quantum computing, chemistry, biology, drug design) unless the role's own work is building ML models.

When a posting is ambiguous, answer false unless it describes hands-on work with models.

Also give the kind of role (use "not_ai" when ai_job is false) and up to four topics the role clearly covers; use an empty list when none apply."""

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

_ROLE_START = re.compile(r"about the role|the role|what you.ll do|responsibilit|in this role|you will|job summary|description:", re.I)


def role_text(description: str) -> str:
    """The part of a posting that describes the role, skipping leading company boilerplate."""
    match = _ROLE_START.search(description)
    start = match.start() if match and match.start() < max(0, len(description) - 400) else 0
    return description[start : start + DESCRIPTION_CHARS]


def classify(client: anthropic.Anthropic, company: str, group: str, title: str, description: str) -> dict:
    """Classify one posting. Returns {"ai_job", "kind", "topics", "input_tokens", "output_tokens"}."""
    posting = f"Company: {company} ({group})\nTitle: {title}\n\nPosting:\n{role_text(description)}"
    response = client.messages.create(
        model=MODEL,
        max_tokens=300,
        thinking={"type": "disabled"},
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": posting}],
    )
    if response.stop_reason != "end_turn":
        raise ValueError(f"classification stopped early: {response.stop_reason}")
    verdict = json.loads(next(b.text for b in response.content if b.type == "text"))
    verdict["input_tokens"] = response.usage.input_tokens
    verdict["output_tokens"] = response.usage.output_tokens
    return verdict
