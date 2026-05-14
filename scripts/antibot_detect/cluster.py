"""Кластеризация доменов в операторские группы (Union-Find).

Принцип: домены A и B попадают в один кластер, если у них совпал хоть один
«сильный» ключ:

- `tls_spki_sha256` — одинаковый публичный ключ TLS (даже если сертификат
  ротировали — оператор обычно сохраняет ключ);
- `favicon_sha256` — операторы редко меняют favicon между зеркалами;
- `html_head_sha256` — совпавший нормализованный `<head>`;
- `px_node_id` — одна и та же серверная нода PerimeterX = тот же license;
- `tls_san` overlap — у двух доменов >=2 общих SAN, либо хотя бы один общий
  SAN, который не равен hostname одного из них;
- `ip_v4` overlap — одинаковый IP-адрес.

Слабые сигналы (`asn`, `cf_ray_dc`, `tls_issuer_cn`) кластеры не объединяют,
но сохраняются в отчёте и могут поднимать confidence.

`shared_risk`:
- **high**: совпадение по `tls_spki` / `px_node_id` / `favicon` / `html_head`.
  Эти ключи означают «один backend / один license» — антибот делит state.
- **medium**: совпадение только по IP / SAN-overlap. IP может быть shared-CDN.
- **low**: совпадение только по ASN. ASN — это весь интернет-провайдер.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from fingerprint import Fingerprint


@dataclass
class ClusterEdge:
    """Ребро объединения: «A и B попали в один кластер по такому-то ключу»."""

    a: str
    b: str
    key: str  # tls_spki | favicon | html_head | px_node | tls_san_overlap | ip_v4
    value: str  # обрезанное представление общего значения


@dataclass
class Cluster:
    cluster_id: int
    domains: list[str]
    ip_v4: list[str] = field(default_factory=list)
    ip_v6: list[str] = field(default_factory=list)
    asns: list[str] = field(default_factory=list)
    tls_spki_sha256s: list[str] = field(default_factory=list)
    tls_san_union: list[str] = field(default_factory=list)
    tls_issuers: list[str] = field(default_factory=list)
    favicon_sha256s: list[str] = field(default_factory=list)
    html_head_sha256s: list[str] = field(default_factory=list)
    px_node_ids: list[str] = field(default_factory=list)
    cf_ray_dcs: list[str] = field(default_factory=list)
    bot_mgmt_top: dict[str, int] = field(default_factory=dict)  # vendor -> max score
    titles_sample: list[str] = field(default_factory=list)
    shared_risk: str = "low"
    rationale: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "cluster_id": self.cluster_id,
            "domain_count": len(self.domains),
            "domains": self.domains,
            "ip_v4": self.ip_v4,
            "ip_v6": self.ip_v6,
            "asns": self.asns,
            "tls_spki_sha256s": self.tls_spki_sha256s,
            "tls_san_union_size": len(self.tls_san_union),
            "tls_san_union": self.tls_san_union[:100],  # для краткости
            "tls_issuers": self.tls_issuers,
            "favicon_sha256s": self.favicon_sha256s,
            "html_head_sha256s": self.html_head_sha256s,
            "px_node_ids": self.px_node_ids,
            "cf_ray_dcs": self.cf_ray_dcs,
            "bot_mgmt_top": self.bot_mgmt_top,
            "titles_sample": self.titles_sample[:5],
            "shared_risk": self.shared_risk,
            "rationale": self.rationale,
        }


class _UnionFind:
    def __init__(self, items: list[str]) -> None:
        self._parent: dict[str, str] = {x: x for x in items}
        self._rank: dict[str, int] = {x: 0 for x in items}

    def find(self, x: str) -> str:
        while self._parent[x] != x:
            self._parent[x] = self._parent[self._parent[x]]
            x = self._parent[x]
        return x

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if self._rank[ra] < self._rank[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        if self._rank[ra] == self._rank[rb]:
            self._rank[ra] += 1
        return True


def cluster_fingerprints(
    fps: list[Fingerprint],
) -> tuple[list[Cluster], list[ClusterEdge]]:
    """Применить Union-Find. Возвращает кластеры и список рёбер-объединений."""
    by_domain: dict[str, Fingerprint] = {fp.domain: fp for fp in fps}
    uf = _UnionFind(list(by_domain.keys()))
    edges: list[ClusterEdge] = []

    def link(a: str, b: str, key: str, value: str) -> None:
        if uf.union(a, b):
            edges.append(ClusterEdge(a=a, b=b, key=key, value=value))

    # ---- одно-ключевые группировки ----
    def group_by(attr_fn) -> dict:
        idx: dict = {}
        for fp in fps:
            v = attr_fn(fp)
            if v:
                idx.setdefault(v, []).append(fp.domain)
        return idx

    for spki, ds in group_by(lambda fp: fp.tls_spki_sha256).items():
        for d in ds[1:]:
            link(ds[0], d, "tls_spki", spki[:16] + "...")
    for fav, ds in group_by(lambda fp: fp.favicon_sha256).items():
        for d in ds[1:]:
            link(ds[0], d, "favicon", fav[:16] + "...")
    for h, ds in group_by(lambda fp: fp.html_head_sha256).items():
        for d in ds[1:]:
            link(ds[0], d, "html_head", h[:16] + "...")
    for pxn, ds in group_by(lambda fp: fp.px_node_id).items():
        for d in ds[1:]:
            link(ds[0], d, "px_node", pxn)

    # ---- SAN overlap (O(n^2), но n маленькое для прогона по одному батчу) ----
    fps_with_san = [fp for fp in fps if fp.tls_san]
    for i, a in enumerate(fps_with_san):
        for b in fps_with_san[i + 1 :]:
            common = a.tls_san & b.tls_san
            if not common:
                continue
            # Отсекаем тривиальное «общий SAN = собственный hostname»
            non_trivial = common - {a.domain, b.domain}
            if len(common) >= 2 or non_trivial:
                link(
                    a.domain,
                    b.domain,
                    "tls_san_overlap",
                    ",".join(sorted(common))[:80],
                )

    # ---- IP overlap (medium-strong сигнал, объединяет CDN-доменов, но это OK
    # для нашей задачи: shared CDN = shared bot-mgmt configuration обычно) ----
    by_ip: dict[str, list[str]] = {}
    for fp in fps:
        for ip in fp.ip_v4:
            by_ip.setdefault(ip, []).append(fp.domain)
    for ip, ds in by_ip.items():
        # IP shared между >5 доменов — почти точно публичный CDN edge, скипаем.
        if len(ds) > 5:
            continue
        for d in ds[1:]:
            link(ds[0], d, "ip_v4", ip)

    # ---- сборка кластеров ----
    roots: dict[str, list[str]] = {}
    for d in by_domain:
        roots.setdefault(uf.find(d), []).append(d)

    clusters: list[Cluster] = []
    for cid, (_, domains) in enumerate(sorted(roots.items(), key=lambda kv: -len(kv[1])), start=1):
        domains_sorted = sorted(domains)
        c = Cluster(cluster_id=cid, domains=domains_sorted)
        ip_v4: set[str] = set()
        ip_v6: set[str] = set()
        asns: set[str] = set()
        spkis: set[str] = set()
        sans: set[str] = set()
        issuers: set[str] = set()
        favs: set[str] = set()
        heads: set[str] = set()
        px: set[str] = set()
        cf: set[str] = set()
        verdicts: dict[str, int] = {}
        titles: list[str] = []
        for d in domains_sorted:
            fp = by_domain[d]
            ip_v4.update(fp.ip_v4)
            ip_v6.update(fp.ip_v6)
            asns.update(fp.asns)
            if fp.tls_spki_sha256:
                spkis.add(fp.tls_spki_sha256)
            sans.update(fp.tls_san)
            if fp.tls_issuer_cn:
                issuers.add(fp.tls_issuer_cn)
            if fp.favicon_sha256:
                favs.add(fp.favicon_sha256)
            if fp.html_head_sha256:
                heads.add(fp.html_head_sha256)
            if fp.px_node_id:
                px.add(fp.px_node_id)
            if fp.cf_ray_dc:
                cf.add(fp.cf_ray_dc)
            for vendor, score in fp.bot_mgmt_verdicts.items():
                if score > verdicts.get(vendor, 0):
                    verdicts[vendor] = score
            if fp.title:
                titles.append(fp.title)
        c.ip_v4 = sorted(ip_v4)
        c.ip_v6 = sorted(ip_v6)
        c.asns = sorted(asns)
        c.tls_spki_sha256s = sorted(spkis)
        c.tls_san_union = sorted(sans)
        c.tls_issuers = sorted(issuers)
        c.favicon_sha256s = sorted(favs)
        c.html_head_sha256s = sorted(heads)
        c.px_node_ids = sorted(px)
        c.cf_ray_dcs = sorted(cf)
        c.bot_mgmt_top = dict(sorted(verdicts.items(), key=lambda kv: -kv[1]))
        # самые частые titles
        title_counts = Counter(titles)
        c.titles_sample = [t for t, _ in title_counts.most_common(5)]
        # rationale + shared_risk
        c.rationale = _explain_cluster(c, edges)
        c.shared_risk = _rate_risk(c, edges)
        clusters.append(c)
    return clusters, edges


def _explain_cluster(cluster: Cluster, edges: list[ClusterEdge]) -> list[str]:
    """Собрать список причин, по которым домены попали в этот кластер."""
    if len(cluster.domains) <= 1:
        return ["singleton"]
    reasons: set[str] = set()
    member = set(cluster.domains)
    for e in edges:
        if e.a in member and e.b in member:
            reasons.add(f"{e.key}:{e.value}")
    return sorted(reasons)


def _rate_risk(cluster: Cluster, edges: list[ClusterEdge]) -> str:
    if len(cluster.domains) <= 1:
        return "isolated"
    member = set(cluster.domains)
    keys_used = {e.key for e in edges if e.a in member and e.b in member}
    strong = {"tls_spki", "favicon", "html_head", "px_node"}
    if keys_used & strong:
        return "high"
    if "tls_san_overlap" in keys_used or "ip_v4" in keys_used:
        return "medium"
    return "low"
