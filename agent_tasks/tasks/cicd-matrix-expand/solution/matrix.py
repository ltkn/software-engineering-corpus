def expand(matrix: dict) -> list[dict]:
    """Cartesian product of the axes, with include merged and exclude removed."""
    axes = {k: v for k, v in matrix.items() if k not in ("include", "exclude")}
    rows = [{}]
    for k, values in axes.items():
        rows = [{**r, k: v} for r in rows for v in values]
    for inc in matrix.get("include") or []:
        if not isinstance(inc, dict):
            continue
        axis_keys = [k for k in axes if k in inc]
        matched = [r for r in rows if all(r.get(k) == inc[k] for k in axis_keys)]
        if matched:
            for r in matched:
                r.update(inc)
        else:
            rows.append(dict(inc))
    out = []
    for r in rows:
        drop = False
        for ex in matrix.get("exclude") or []:
            if isinstance(ex, dict) and ex and all(k in r and r[k] == v for k, v in ex.items()):
                drop = True
        if not drop:
            out.append(r)
    return out
