"""Contador de uso del modelo (llamadas y tokens)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0   # tokens de entrada (lo que se le envía al modelo)
    output_tokens: int = 0   # tokens de salida (respuesta + "pensamiento" interno, que también cuenta)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.output_tokens

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.output_tokens += other.output_tokens

    def copy(self) -> "Usage":
        return Usage(self.calls, self.prompt_tokens, self.output_tokens)
