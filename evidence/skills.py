"""Canonical skill vocabulary + synonyms (owner: Naman).

Every skill that reaches the ledger, the role requirements or the checker is normalised through here, so
"postgres", "PostgreSQL" and "psycopg2" all compare equal.
"""
from __future__ import annotations

import re

# canonical skill -> terms that count as that skill (lowercase; matched on word boundaries)
SYNONYMS: dict[str, tuple[str, ...]] = {
    "python": ("python", "pip", "pytest", "django", "flask"),
    "fastapi": ("fastapi", "starlette", "uvicorn"),
    "postgresql": ("postgresql", "postgres", "psycopg", "psycopg2", "asyncpg", "pg"),
    "mysql": ("mysql", "mariadb"),
    "sqlite": ("sqlite", "sqlite3"),
    "sql": ("sql", "sqlalchemy"),
    "mongodb": ("mongodb", "mongo", "pymongo", "mongoose"),
    "redis": ("redis", "aioredis"),
    "kafka": ("kafka", "confluent-kafka", "aiokafka"),
    "react": ("react", "reactjs", "react-dom", "jsx", "tsx"),
    "nextjs": ("nextjs", "next.js", "next"),
    "typescript": ("typescript", "ts", "tsc", "tsx"),
    "javascript": ("javascript", "js", "node", "nodejs", "node.js", "npm"),
    "nodejs": ("nodejs", "node.js", "node", "express"),
    "docker": ("docker", "dockerfile", "docker-compose", "compose"),
    "kubernetes": ("kubernetes", "k8s", "kubectl", "helm"),
    "aws": ("aws", "boto3", "s3", "ec2", "lambda", "dynamodb", "amazon"),
    "gcp": ("gcp", "google cloud", "bigquery", "gcloud"),
    "azure": ("azure",),
    "graphql": ("graphql", "apollo"),
    "grpc": ("grpc", "protobuf"),
    "pytorch": ("pytorch", "torch"),
    "tensorflow": ("tensorflow", "keras"),
    "machine learning": ("machine learning", "ml", "scikit-learn", "sklearn", "xgboost"),
    "llm": ("llm", "openai", "anthropic", "langchain", "transformers"),
    "go": ("go", "golang"),
    "rust": ("rust", "cargo"),
    "java": ("java", "maven", "spring"),
    "kotlin": ("kotlin",),
    "c++": ("c++", "cpp"),
    "ruby": ("ruby", "rails"),
    "ci/cd": ("ci/cd", "ci", "cd", "github actions", "github-actions", "jenkins", "circleci", "gitlab-ci"),
    "testing": ("testing", "pytest", "unittest", "jest", "mocha", "vitest", "junit"),
    "terraform": ("terraform", "tf"),
    "linux": ("linux", "bash", "shell"),
    "rest": ("rest", "restful", "openapi"),
    "websockets": ("websockets", "websocket", "socket.io"),
    "celery": ("celery",),
    "elasticsearch": ("elasticsearch", "opensearch"),
    "spark": ("spark", "pyspark"),
    "airflow": ("airflow",),
}

# loose phrase -> canonical (what an LLM or a posting might write)
ALIASES: dict[str, str] = {
    "postgres": "postgresql", "psql": "postgresql", "pg": "postgresql", "k8s": "kubernetes",
    "golang": "go", "js": "javascript", "ts": "typescript", "node": "nodejs", "node.js": "nodejs",
    "reactjs": "react", "react.js": "react", "next.js": "nextjs", "ml": "machine learning",
    "cicd": "ci/cd", "ci": "ci/cd", "github actions": "ci/cd", "unit testing": "testing", "tests": "testing",
    "amazon web services": "aws", "google cloud": "gcp", "py": "python", "cpp": "c++", "mongo": "mongodb",
    "rest api": "rest", "restful": "rest", "large language models": "llm", "openai": "llm",
}

# terms too short or too common to count as proof by themselves (need a stronger context match)
_WEAK = {"py", "pg", "ci", "cd", "ts", "js", "go", "ml", "tf", "next", "node", "select", "compose", "shell",
         "amazon", "pip", "spring"}

CANONICAL: tuple[str, ...] = tuple(sorted(SYNONYMS))


def canonical(term: str) -> str | None:
    """`Postgres` -> `postgresql`; None when the term isn't in the vocabulary."""
    t = re.sub(r"\s+", " ", (term or "").strip().lower())
    if t in SYNONYMS:
        return t
    if t in ALIASES:
        return ALIASES[t]
    for skill, terms in SYNONYMS.items():
        if t in terms and t not in _WEAK:
            return skill
    return None


def normalize(term: str) -> str:
    """Canonical skill, or the cleaned lowercase term when unknown (requirements may use niche tech)."""
    return canonical(term) or re.sub(r"\s+", " ", (term or "").strip().lower())


def terms_for(skill: str) -> tuple[str, ...]:
    """Every surface form that counts as `skill` (including itself)."""
    skill = normalize(skill)
    return tuple(dict.fromkeys((skill, *SYNONYMS.get(skill, ()))))


def _pattern(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9+#]){re.escape(term)}(?![A-Za-z0-9+#])", re.IGNORECASE)


_GO_LANG = re.compile(r"(?:\bgolang\b|\bgo\.mod\b|\bgoroutines?\b|\bgo (?:modules?|test|build)\b|"
                      r"(?<=[a-z,] )Go(?=[\s,.;:)]|$)(?!\s+(?:to|over|ahead|live|home|on|through|back|for)\b))")


def mentions(skill: str, text: str, *, strict: bool = False) -> bool:
    """True if `text` contains the skill or a synonym on word boundaries.

    strict=True is for prose (drafts, replies): short ambiguous terms ("go", "ci", "pg", ...) are ignored unless
    they are unmistakable (e.g. "golang", or a capitalised "Go" used as a language), so the English word "go"
    never counts as a skill.
    """
    skill = normalize(skill)
    for term in terms_for(skill):
        if strict and term in _WEAK and term != skill:
            continue
        if strict and skill == "go" and term == "go":
            continue                                   # handled by _GO_LANG below
        if strict and term == skill and term in _WEAK and len(term) <= 2 and skill != "go":
            continue
        if _pattern(term).search(text):
            return True
    return bool(strict and skill == "go" and _GO_LANG.search(text))


def skills_in(text: str) -> list[str]:
    """Canonical skills mentioned in `text` (strict matching)."""
    return [s for s in CANONICAL if mentions(s, text, strict=True)]
