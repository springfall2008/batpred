"""Currency-relative precision for monetary planning calculations."""


def round_currency(value, scale, digits=4):
    """Round at the planner's economic resolution and return local minor units."""
    if scale == 1.0:
        return round(value, digits)
    return round(value / scale, digits) * scale
