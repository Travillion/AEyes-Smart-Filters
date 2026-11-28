import numpy as np
from numpy.typing import NDArray

RGBImage = NDArray[np.uint8]


def _validate_image(image: RGBImage) -> None:
    """Validate an 8-bit RGB image."""
    if not isinstance(image, np.ndarray):
        raise TypeError("Image must be a NumPy array.")

    if image.dtype != np.uint8:
        raise TypeError("Image must use uint8 pixel values.")

    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("Image must have shape (height, width, 3).")

    if image.shape[0] == 0 or image.shape[1] == 0:
        raise ValueError("Image cannot be empty.")


def apply_gamma_correction(
    image: RGBImage,
    gamma: float = 0.7,
) -> RGBImage:
    """
    Apply gamma correction to an RGB image.

    Gamma below 1 brightens shadows.
    Gamma above 1 darkens the image.
    Gamma equal to 1 preserves the original appearance.

    The input image is never modified.
    """
    _validate_image(image)

    if not np.isfinite(gamma) or gamma <= 0:
        raise ValueError("Gamma must be a finite positive number.")

    if gamma == 1.0:
        return image.copy()

    lookup = np.arange(256, dtype=np.float32) / 255.0
    lookup = np.power(lookup, gamma) * 255.0
    lookup = np.clip(np.rint(lookup), 0, 255).astype(np.uint8)

    return lookup[image]


def adjust_contrast(
    image: RGBImage,
    factor: float = 1.2,
) -> RGBImage:
    """
    Adjust image contrast around the midpoint of the 8-bit range.

    A factor above 1 increases contrast.
    A factor below 1 decreases contrast.
    A factor of 1 preserves the original appearance.

    The input image is never modified.
    """
    _validate_image(image)

    if not np.isfinite(factor) or factor < 0:
        raise ValueError("Contrast factor must be finite and non-negative.")

    if factor == 1.0:
        return image.copy()

    adjusted = (image.astype(np.float32) - 127.5) * factor + 127.5

    return np.clip(np.rint(adjusted), 0, 255).astype(np.uint8)


def enhance_frame(
    image: RGBImage,
    gamma: float = 1.0,
    contrast: float = 1.0,
) -> RGBImage:
    """
    Create an enhanced copy of an RGB frame.

    Gamma correction is applied first, followed by contrast adjustment.
    Defaults produce an unchanged copy.
    """
    _validate_image(image)

    result = image.copy()

    if gamma != 1.0:
        result = apply_gamma_correction(result, gamma)

    if contrast != 1.0:
        result = adjust_contrast(result, contrast)

    return result
