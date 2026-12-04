def round_half_up(n: int, d: int) -> int:
    if n < 0 or d <= 0:
        raise ValueError("round_half_up needs n >= 0 and d > 0")
    return (2 * n + d) // (2 * d)
