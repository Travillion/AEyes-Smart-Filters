import pytest

from tools.run_directed_scene_assessment import build_parser


@pytest.mark.parametrize("batch_size", [1, 2, 3, 4, 8, 12, 16, 20, 100])
def test_cli_accepts_any_positive_integer_batch_size(batch_size):
    args = build_parser().parse_args(
        [
            "--archive-manifest",
            "archive-manifest.json",
            "--output",
            "runs/test",
            "--batch-size",
            str(batch_size),
        ]
    )

    assert args.batch_size == batch_size


@pytest.mark.parametrize("batch_size", ["0", "-1"])
def test_cli_rejects_non_positive_batch_sizes(batch_size):
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            [
                "--archive-manifest",
                "archive-manifest.json",
                "--output",
                "runs/test",
                "--batch-size",
                batch_size,
            ]
        )
