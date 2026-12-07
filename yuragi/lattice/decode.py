"""Decode result types shared by the token Viterbi, n-best and bunsetsu layers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Piece:
    surface: str
    reading: str
    lid: int
    cost: int
    # Token DAG metadata.
    start: int = 0
    end: int = 0
    rid: int = 0
    literal: bool = False
    # A piece of a learned span or pair row: it stays in its row's clause (bunsetsu.segments_from).
    learned: bool = False
    # The learned row (learning.Confirmation) whose arc gave this piece, if any.
    row: object = None
    lead: bool = False  # the first piece of a learned clause: a clause boundary


@dataclass
class DecodeResult:
    reading: str
    surface: str
    score: int
    pieces: list[Piece]
