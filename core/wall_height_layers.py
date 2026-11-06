"""Wall height split into horizontal layers, bottom (layer 1) upward.

The last layer is never typed. It is the wall height minus the layers below it.
"""


def refresh_wall_height_layers(height, layers):
    """Return layer heights in mm from the bottom.

    Fewer than two layers means the wall is one piece. Raises ValueError when
    the lower layers cannot leave a positive top layer.
    """
    if layers in (None, '', []):
        return []
    if not isinstance(layers, list):
        raise ValueError('Height layers must be a list of heights in mm.')
    if len(layers) < 2:
        return []

    try:
        entered = [float(value) for value in layers[:-1]]
    except (TypeError, ValueError):
        raise ValueError('Each layer height must be a number.')

    if any(value <= 0 for value in entered):
        raise ValueError('Each lower layer height must be greater than 0. Layer 1 is the bottom.')

    try:
        total = float(height)
    except (TypeError, ValueError):
        raise ValueError('Wall height is required before layers can be calculated.')

    used = sum(entered)
    if used >= total - 0.01:
        raise ValueError(
            f'Lower layers add up to {used:.0f} mm, which must stay under the wall height '
            f'({total:.0f} mm). The top layer is the remainder.'
        )

    last = round(total - used, 3)
    return [round(value, 3) for value in entered] + [last]
