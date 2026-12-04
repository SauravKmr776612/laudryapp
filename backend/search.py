"""
SEARCH  (diagram: "Hybrid index" + "Retrieve: filter, then search")

Simple BM25 keyword search written by hand (no extra library).
BM25 idea: a record scores high if it contains the question's words,
especially RARE words, and the record is not just long.
"""
import math
import re
from collections import Counter

STOPWORDS = {"the", "a", "an", "is", "are", "of", "to", "for", "and", "or", "in", "on", "what",
             "how", "do", "does", "i", "my", "me", "can", "be", "must", "with", "show", "about"}


def tokenize(text):
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS]
    # very simple "stemming": invoices -> invoice, changes -> change
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words]


class SearchIndex:
    def __init__(self):
        self.docs = []                       # list of (record, word_counts, length)

    def add(self, record):
        words = tokenize(record["title"] + " " + record["topic"] + " " + record["text"])
        self.docs.append((record, Counter(words), len(words)))

    def search(self, question, is_allowed, top_k=4):
        # 1) FILTER FIRST: the user can never retrieve what they may not see
        docs = [d for d in self.docs if is_allowed(d[0])]
        if not docs:
            return []
        # 2) THEN SEARCH with BM25
        n = len(docs)
        avg_len = sum(d[2] for d in docs) / n
        q_words = set(tokenize(question))
        df = {w: sum(1 for d in docs if w in d[1]) for w in q_words}   # how many docs have word w
        scored = []
        for record, counts, length in docs:
            score = 0.0
            for w in q_words:
                if counts[w] == 0:
                    continue
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))     # rare word -> bigger
                tf = counts[w]
                score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / avg_len))
            if score > 0:
                scored.append((score, record))
        scored.sort(key=lambda x: -x[0])
        return [record for score, record in scored[:top_k]]
