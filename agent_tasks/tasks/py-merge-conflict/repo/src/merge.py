"""Merge two sorted unique lists, keeping the latest value on duplicate keys."""


def merge_latest(left, right):
<<<<<<< HEAD
    out = list(left)
    for item in right:
        if item not in out:
            out.append(item)
    return out
=======
    out = []
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] < right[j]:
            out.append(left[i]); i += 1
        elif right[j] < left[i]:
            out.append(right[j]); j += 1
        else:
            out.append(right[j]); i += 1; j += 1
    out.extend(left[i:]); out.extend(right[j:])
    return out
>>>>>>> feature/sorted-merge
