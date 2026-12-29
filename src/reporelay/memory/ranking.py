"""Small-corpus BM25 with Han unigrams and bigrams."""

import math
import re
from collections import Counter


def terms(value: str) -> Counter[str]:
    counts = Counter()
    for han, word in re.findall(r"([㐀-鿿]+)|([^㐀-鿿\W_]+)", value.casefold()):
        if han:
            counts.update(han)
            counts.update(han[i : i + 2] for i in range(len(han) - 1))
        else:
            counts[word] += 1
    return counts


def rank(query, docs, literal=False):
    q = query.casefold()
    corpus = {key: terms(value) for key, value in docs.items()}
    freq = Counter(t for doc in corpus.values() for t in doc)
    n = len(docs)
    avg = sum(doc.total() for doc in corpus.values()) / max(1, n) or 1
    tokens = terms(query)
    scores = {}
    for key, doc in corpus.items():
        score = float(q in docs[key].casefold())
        if not literal:
            k = 1.2 * (0.25 + 0.75 * doc.total() / avg)
            for t in sorted(tokens.keys() & doc.keys()):
                score += math.log((n + 1) / (freq[t] + 0.5)) * 2.2 * doc[t] / (doc[t] + k)
        if score > 0 and math.isfinite(score):
            scores[key] = score
    return sorted(scores, key=lambda key: (-scores[key], key))
