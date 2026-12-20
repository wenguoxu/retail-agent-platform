"""Offline Chinese character BM25 baseline and document-level retrieval scoring."""
import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def tokens(text):
    for part in re.findall(r'[\u4e00-\u9fff]+|[a-z0-9]+', text.lower()):
        if part.isascii():
            yield part
        else:
            yield from part
            for i in range(len(part) - 1):
                yield part[i:i+2]


def make_bm25(documents, k1=1.5, b=0.75):
    counts = {key: Counter(tokens(doc)) for key, doc in documents.items()}
    sizes = {key: sum(freq.values()) for key, freq in counts.items()}
    n = len(documents)
    average = sum(sizes.values()) / n
    df = Counter(word for freq in counts.values() for word in freq)
    weights = {word: math.log(1 + (n - freq + 0.5) / (freq + 0.5))
               for word, freq in df.items()}

    def search(query):
        terms = sorted(set(tokens(query)))
        scores = {}
        for doc_id, freq in counts.items():
            penalty = k1 * (1 - b + b * sizes[doc_id] / average)
            score = sum(weights[t] * freq[t] * (k1 + 1) / (freq[t] + penalty)
                        for t in terms if freq[t])
            if score > 0:
                scores[doc_id] = score
        return sorted(scores, key=lambda key: (-scores[key], key))

    return search


def score(rows, doc_ids, predictions):
    query_ids = {q["id"] for q in rows}
    if len(query_ids) != len(rows) or set(predictions) != query_ids:
        raise ValueError("Supply exactly one prediction for each query ID, using [] for no hits.")
    details = []
    for q in rows:
        gold = set(q["relevant_doc_ids"])
        ranking = predictions[q["id"]]
        if not gold or gold - doc_ids:
            raise ValueError("Missing gold document for " + q["id"])
        if not isinstance(ranking, list) or not all(isinstance(x, str) for x in ranking):
            raise ValueError("Ranked document IDs must be a list of strings")
        ranking = list(dict.fromkeys(ranking))
        if set(ranking) - doc_ids:
            raise ValueError("Unexpected document ID for " + q["id"])
        first = next((idx for idx, key in enumerate(ranking, 1) if key in gold), None)
        details.append(dict(id=q["id"], query=q["query"], gold=sorted(gold), top3=ranking[:3],
                            hit_at_1=int(first == 1), recall_at_3=len(gold.intersection(ranking[:3])) / len(gold),
                            reciprocal_rank=1/first if first else 0))
    return {name: sum(r[name] for r in details) / len(rows)
            for name in ("hit_at_1", "recall_at_3", "reciprocal_rank")}, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, help="JSON object mapping each query id to ordered document ids")
    parser.add_argument("--output", type=Path, help="New report path")
    args = parser.parse_args()
    docs = {p.stem: p.read_text(encoding="utf-8") for p in sorted((ROOT / "knowledge").glob("*.md"))}
    data = ROOT / "eval/dataset/rag_eval.jsonl"
    rows = [json.loads(line) for line in data.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.predictions:
        predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
        method = "external"
    else:
        search = make_bm25(docs)
        predictions = {q["id"]: search(q["query"]) for q in rows}
        method = "BM25_chars_and_bigrams"
    scores, details = score(rows, set(docs), predictions)
    summary = dict(method=method, documents=len(docs), queries=len(rows),
                   hit_at_1_count=sum(d["hit_at_1"] for d in details),
                   hit_at_1=scores["hit_at_1"], recall_at_3=scores["recall_at_3"],
                   mrr=scores["reciprocal_rank"])
    if args.output:
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(dict(summary=summary, details=details), f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
