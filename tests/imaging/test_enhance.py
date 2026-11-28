import numpy as np
import pytest

from aeyes.imaging.enhance import (
    adjust_contrast,
    apply_gamma_correction,
    enhance_frame,
)


@pytest.fixture
def sample_image():
    """Create a small RGB image with dark, middle, and bright values."""
    return np.array(
        [
            [[20, 20, 20], [64, 64, 64], [128, 128, 128]],
            [[192, 192, 192], [240, 240, 240], [255, 255, 255]],
        ],
        dtype=np.uint8,
    )


def test_gamma_correction_brightens_shadows(sample_image):
    result = apply_gamma_correction(sample_image, gamma=0.65)

    assert result[0, 0, 0] > sample_image[0, 0, 0]
    assert result[0, 1, 0] > sample_image[0, 1, 0]


def test_gamma_correction_preserves_highlights_order(sample_image):
    result = apply_gamma_correction(sample_image, gamma=0.65)

    assert result[1, 1, 0] < result[1, 2, 0]
    assert result[1, 2, 0] == 255


def test_gamma_one_returns_identical_copy(sample_image):
    result = apply_gamma_correction(sample_image, gamma=1.0)

    np.testing.assert_array_equal(result, sample_image)
    assert result is not sample_image


def test_contrast_increases_difference(sample_image):
    result = adjust_contrast(sample_image, factor=1.5)

    original_difference = int(sample_image[1, 0, 0]) - int(sample_image[0, 1, 0])
    enhanced_difference = int(result[1, 0, 0]) - int(result[0, 1, 0])

    assert enhanced_difference > original_difference


def test_contrast_one_returns_identical_copy(sample_image):
    result = adjust_contrast(sample_image, factor=1.0)

    np.testing.assert_array_equal(result, sample_image)
    assert result is not sample_image


def test_enhance_frame_combines_operations(sample_image):
    result = enhance_frame(
        sample_image,
        gamma=0.65,
        contrast=1.15,
    )

    assert result.shape == sample_image.shape
    assert result.dtype == np.uint8
    assert not np.array_equal(result, sample_image)


def test_enhancement_does_not_modify_original(sample_image):
    original = sample_image.copy()

    enhance_frame(sample_image, gamma=0.65, contrast=1.2)

    np.testing.assert_array_equal(sample_image, original)


@pytest.mark.parametrize("gamma", [0, -1, float("nan"), float("inf")])
def test_invalid_gamma_is_rejected(sample_image, gamma):
    with pytest.raises(ValueError):
        apply_gamma_correction(sample_image, gamma)


@pytest.mark.parametrize("factor", [-1, float("nan"), float("inf")])
def test_invalid_contrast_is_rejected(sample_image, factor):
    with pytest.raises(ValueError):
        adjust_contrast(sample_image, factor)


def test_invalid_image_shape_is_rejected():
    image = np.zeros((100, 100), dtype=np.uint8)

    with pytest.raises(ValueError):
        apply_gamma_correction(image)


def test_invalid_image_dtype_is_rejected():
    image = np.zeros((100, 100, 3), dtype=np.float32)

    with pytest.raises(TypeError):
        apply_gamma_correction(image)
