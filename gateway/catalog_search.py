"""Small dependency-free ranked search over the live, authorized Registry rows.

FastMCP's static always_visible transform does not model source-specific mutable
pins and grants on a shared provider. Keep this ranking separate from dispatch.
"""
import json
import math
import re
from collections import Counter


def _words(value):
    return re.findall(r"[^\W_]+", value.casefold(), flags=re.UNICODE)


def rank_tools(rows, query, limit):
    """BM25-style ranking with extra weight for exact name matches."""
    terms = set(_words(query))
    if not terms:
        return sorted(rows, key=lambda row: row["public_name"])[:limit]
    documents = []
    for row in rows:
        name = " ".join((row["public_name"], row["upstream_name"], row["title"] or "",
                         *json.loads(row["aliases"])))
        description = row["description_override"] if row["description_override"] is not None else row["description"]
        words = _words(name) * 3 + _words(description)
        documents.append((row, Counter(words), len(words)))
    average = sum(length for _, _, length in documents) / max(len(documents), 1) or 1
    frequency = {term: sum(term in counts for _, counts, _ in documents) for term in terms}
    ranked = []
    for row, counts, length in documents:
        score = 0.0
        for term in terms:
            count = counts[term]
            if count:
                df = frequency[term]
                idf = math.log(1 + (len(documents) - df + 0.5) / (df + 0.5))
                score += idf * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * length / average))
        if query.casefold().strip() in {n.casefold() for n in
                [row["public_name"], row["upstream_name"], *json.loads(row["aliases"])]}:
            score += 1000
        if score:
            ranked.append((score, row))
    ranked.sort(key=lambda item: (-item[0], item[1]["public_name"]))
    return [row for _, row in ranked[:limit]]
