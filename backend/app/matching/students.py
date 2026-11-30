"""Kinds and hashtags for student items, from generic words (no school list)."""
from __future__ import annotations

import re

KINDS = {
    "LISTE": ("📋", "لوائح ونتائج", "Listes et résultats"),
    "CPGE": ("📐", "الأقسام التحضيرية", "CPGE"),
    "MASTER": ("🎓", "الماستر", "Master"),
    "DOCTORAT": ("🔬", "الدكتوراه", "Doctorat"),
    "BAC": ("🎒", "بعد الباكالوريا", "Après le bac"),
    "ETUDES": ("📚", "الدراسة", "Études"),
}
HASHTAGS = {
    "LISTE": "لوائح_ونتائج", "CPGE": "CPGE", "MASTER": "ماستر",
    "DOCTORAT": "دكتوراه", "BAC": "بعد_الباكالوريا", "ETUDES": "الدراسة",
}

# Order matters: a results list of a CPGE is first a list.
# Latin words match whole words only ("liste" is inside "Spécialistes").
_RULES = [
    ("LISTE", r"\br[ée]sultats?\b|\blistes?\b|\bpr[ée]s[ée]lection\b|\badmis\b|\bconvoqu[ée]s?\b"
              r"|\battente\b|نتائج|لوائح|لائحة|الانتقاء|المقبولين|الناجحين"),
    ("CPGE", r"\bcpge\b|\bclasses? pr[ée]paratoires?\b|الأقسام التحضيرية|الاقسام التحضيرية"),
    ("DOCTORAT", r"\bdoctorats?\b|\bced\b|الدكتوراه"),
    ("MASTER", r"\bmasters?\b|ماستر|الماستر"),
    ("BAC", r"\bbac\b|\bconcours\b|\binscriptions?\b|\bcandidatures?\b|الباك|مباراة|الترشيح|التسجيل"),
]
_COMPILED = [(k, re.compile(p, re.IGNORECASE)) for k, p in _RULES]


def classify(title: str, categories: list[str] | None = None) -> str:
    text = " ".join([title or "", *(categories or [])])
    for kind, rx in _COMPILED:
        if rx.search(text):
            return kind
    return "ETUDES"


def label(kind: str, lang: str = "ar") -> str:
    emoji, ar, fr = KINDS.get(kind, KINDS["ETUDES"])
    return f"{emoji} {ar if lang == 'ar' else fr}"


def hashtags(kind: str) -> str:
    tags = ["الطلبة", HASHTAGS.get(kind, "الدراسة")]
    return " ".join(f"#{t}" for t in tags)
