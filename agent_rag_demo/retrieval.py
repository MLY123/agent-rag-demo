# -*- coding: utf-8 -*-
"""检索层：BM25 + 哈希向量（免依赖）+ RRF 混合融合 + 可见域过滤。

设计取舍：
- 不依赖任何第三方库，`python -m agent_rag_demo eval` 开箱即跑；
- 向量用字符 n-gram 哈希（HashingEmbedder）代替 BGE-M3，保证离线可复现；
  真实工程里把 Embedder 换成 BGE-M3 即可，接口一致；
- 融合用 RRF（Reciprocal Rank Fusion）而不是分数加权，
  因为 BM25 与 cos 的量纲不同，加权需要调参，RRF 只要排名即可。
"""

import hashlib
import math
import re
from collections import Counter

_LATIN = re.compile(r"[A-Za-z]+|\d+")
_CJK = re.compile(r"[\u4e00-\u9fff]")

VECTOR_DIM = 512


def tokenize(text: str) -> list:
    """中文按字符 bigram，英文/数字按词。纯 stdlib，无分词依赖。"""
    toks = [m.group(0).lower() for m in _LATIN.finditer(text)]
    chars = _CJK.findall(text)
    toks.extend(chars[i] + chars[i + 1] for i in range(len(chars) - 1))
    if len(chars) == 1:
        toks.append(chars[0])
    return toks


class BM25:
    """标准 Okapi BM25。"""

    def __init__(self, docs: list, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.doc_ids = [d["id"] for d in docs]
        self.tfs = [Counter(tokenize(d["title"] + " " + d["text"])) for d in docs]
        self.lens = [sum(tf.values()) for tf in self.tfs]
        self.avg_len = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        df = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(docs)
        self.idf = {
            t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()
        }

    def scores(self, query: str) -> dict:
        qtoks = tokenize(query)
        out = {}
        for i, doc_id in enumerate(self.doc_ids):
            tf, dl = self.tfs[i], self.lens[i]
            s = 0.0
            for t in qtoks:
                if t not in tf:
                    continue
                f = tf[t]
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / (self.avg_len or 1))
                )
            out[doc_id] = s
        return out


class HashingEmbedder:
    """字符 n-gram 哈希向量，替代 BGE-M3 的免依赖版本。"""

    def __init__(self, dim: int = VECTOR_DIM):
        self.dim = dim

    def _idx(self, token: str) -> int:
        return int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % self.dim

    def encode(self, text: str) -> list:
        vec = [0.0] * self.dim
        for t in tokenize(text):
            vec[self._idx(t)] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec

    @staticmethod
    def cosine(a: list, b: list) -> float:
        return sum(x * y for x, y in zip(a, b))


class HybridRetriever:
    """BM25 + 向量 + RRF 融合；支持可见域过滤（data scope）。"""

    def __init__(self, docs: list, embedder=None, rrf_k: int = 60, weights=(1.0, 1.0)):
        self.docs = docs
        self.by_id = {d["id"]: d for d in docs}
        self.bm25 = BM25(docs)
        self.embedder = embedder or HashingEmbedder()
        self.doc_vecs = {
            d["id"]: self.embedder.encode(d["title"] + " " + d["text"]) for d in docs
        }
        self.rrf_k = rrf_k
        self.weights = weights  # (bm25 权重, 向量权重)

    def _visible(self, allowed_domains):
        if not allowed_domains:
            return set(self.by_id)
        allowed_domains = set(allowed_domains)
        return {d["id"] for d in self.docs if d["domain"] in allowed_domains}

    def search(self, query: str, top_k: int = 3, allowed_domains=None) -> list:
        visible = self._visible(allowed_domains)
        bm25 = {k: v for k, v in self.bm25.scores(query).items() if k in visible}
        qv = self.embedder.encode(query)
        dense = {
            did: self.embedder.cosine(qv, vec)
            for did, vec in self.doc_vecs.items()
            if did in visible
        }
        return self._fuse([bm25, dense], top_k, self.weights)

    def search_bm25_only(self, query: str, top_k: int = 3) -> list:
        s = self.bm25.scores(query)
        return sorted(s.items(), key=lambda kv: -kv[1])[:top_k]

    def search_dense_only(self, query: str, top_k: int = 3) -> list:
        qv = self.embedder.encode(query)
        s = {did: self.embedder.cosine(qv, vec) for did, vec in self.doc_vecs.items()}
        return sorted(s.items(), key=lambda kv: -kv[1])[:top_k]

    def _fuse(self, ranked_lists: list, top_k: int, weights=None) -> list:
        """加权 RRF：score(d) = Σ w_i / (k + rank_i(d))，rank 从 1 开始。

        等权 RRF 会稀释 BM25 的强信号（术语型问题尤其明显），
        所以这里保留权重参数，用评测集把权重调出来，而不是拍脑袋。
        """
        weights = weights or (1.0,) * len(ranked_lists)
        fused = Counter()
        for scores, w in zip(ranked_lists, weights):
            for rank, (did, _) in enumerate(
                sorted(scores.items(), key=lambda kv: -kv[1]), start=1
            ):
                fused[did] += w / (self.rrf_k + rank)
        return sorted(fused.items(), key=lambda kv: -kv[1])[:top_k]

