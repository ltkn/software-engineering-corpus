def expand(matrix: dict) -> list[dict]:
    axes = {k: v for k, v in matrix.items() if k not in ("include", "exclude")}
    rows = [{}]
    for k, values in axes.items():
        rows = [{**r, k: v} for r in rows for v in values]
    for inc in matrix.get("include") or []:
        rows.append(dict(inc))
    return rows
