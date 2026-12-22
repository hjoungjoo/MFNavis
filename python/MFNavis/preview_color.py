"""Colour corrections shared by the LCD and LiveCam preview layers."""

import numpy as np


def soft_ir_cut(red, green, blue):
    """Reduce red/magenta cast in the final floating-point planes, in place.

    RGB alone cannot separate visible light and IR. Only reduce red above
    green and the blue component shared by that excess, preserving neutrals.
    """
    excess = np.maximum(red - green, 0)
    blue -= 0.30 * np.minimum(excess, np.maximum(blue - green, 0))
    red -= 0.45 * excess
