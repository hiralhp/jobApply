"""LLM classifier using Groq — called when rule-based confidence is below threshold."""
from __future__ import annotations

from typing import Optional


class LlmClassifier:
    CONFIDENCE_THRESHOLD = 0.65  # invoke LLM when rule confidence < this

    _groq_key: str = ""
    _enabled: bool = False

    @classmethod
    def configure(cls, key: str, enabled: bool) -> None:
        cls._groq_key = key
        cls._enabled = enabled

    def classify(self, subject: str, body: str, sender: str) -> Optional[object]:
        if not self._enabled or not self._groq_key:
            return None
        try:
            from groq import Groq
            from .models import ClassificationResult

            client = Groq(api_key=self._groq_key)
            body_snippet = (body or "").strip()[:2500]
            prompt = (
                "Classify this job application email into exactly one category:\n"
                "- confirmation  (application received, no decision yet)\n"
                "- rejection     (they are NOT moving forward with you)\n"
                "- interview     (they want to schedule a call or interview)\n"
                "- offer         (they are offering you the job)\n"
                "- unknown       (cannot determine)\n\n"
                "Reply with ONE WORD only.\n\n"
                f"Subject: {subject}\n\nBody:\n{body_snippet}"
            )
            resp = client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": prompt}],
                max_tokens=5,
                temperature=0,
            )
            raw = resp.choices[0].message.content.strip().lower().strip(".")
            valid = {"confirmation", "rejection", "interview", "offer", "unknown"}
            label = raw if raw in valid else next(
                (v for v in valid if v in raw), None
            )
            if not label or label == "unknown":
                return None
            return ClassificationResult(
                label=label,
                confidence=0.80,
                evidence=[f"Groq AI → {label}"],
                score_breakdown={},
                explanation=f"Groq LLM classified as {label} (rules confidence was below {self.CONFIDENCE_THRESHOLD})",
            )
        except Exception:
            return None
