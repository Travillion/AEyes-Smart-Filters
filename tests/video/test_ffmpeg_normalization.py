import pytest

from aeyes.video.ffmpeg_normalization import (
    FFmpegNormalizationError,
    build_normalization_filter,
)


def test_sdr_filter_uses_bt709_auto_range_for_unspecified_metadata():
    filters = build_normalization_filter(
        False,
        {
            "color_range": "0",
            "colorspace": "2",
            "color_primaries": "2",
            "color_trc": "2",
        },
    )

    assert filters.startswith(
        "scale=in_color_matrix=bt709:out_color_matrix=bt709:"
        "in_range=auto:out_range=pc,format=rgb24"
    )
    assert "zscale=" not in filters
    assert "tonemap=" not in filters
    assert "MASTERING_DISPLAY_METADATA" in filters
    assert "CONTENT_LIGHT_LEVEL" in filters


def test_hdr_filter_restores_source_metadata_before_tone_mapping():
    filters = build_normalization_filter(
        True,
        {
            "color_range": "1",
            "colorspace": "9",
            "color_primaries": "9",
            "color_trc": "16",
        },
    )

    assert filters.startswith(
        "setparams=range=limited:color_primaries=bt2020:"
        "color_trc=smpte2084:colorspace=bt2020nc,"
    )
    assert "zscale=transfer=linear:npl=100" in filters
    assert "tonemap=tonemap=hable:desat=0" in filters
    assert filters.endswith(
        "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA,"
        "sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
    )


def test_hdr_filter_rejects_unspecified_source_metadata():
    with pytest.raises(FFmpegNormalizationError, match="unspecified HDR"):
        build_normalization_filter(
            True,
            {
                "color_range": "0",
                "colorspace": "2",
                "color_primaries": "2",
                "color_trc": "2",
            },
        )
