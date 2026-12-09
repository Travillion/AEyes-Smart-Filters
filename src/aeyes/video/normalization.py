from __future__ import annotations

from fractions import Fraction

import av


class FrameNormalizer:
    """Normalize decoded software frames to full-range BT.709/RGB for analysis.

    The graph receives already-decoded frames. It never seeks or decodes, so
    frame selection and source PTS remain owned by the software decoder path.
    A graph is reused while the input frame's structural/color signature stays
    stable, and rebuilt when a stream changes format or color metadata.
    """

    def __init__(self) -> None:
        self._graph: av.filter.Graph | None = None
        self._signature: tuple[object, ...] | None = None

    @staticmethod
    def _frame_signature(frame: av.VideoFrame) -> tuple[object, ...]:
        return (
            frame.width,
            frame.height,
            frame.format.name,
            Fraction(frame.time_base) if frame.time_base else None,
            frame.color_primaries,
            frame.color_trc,
            frame.colorspace,
            frame.color_range,
        )

    def _build_graph(self, frame: av.VideoFrame, is_hdr: bool) -> av.filter.Graph:
        graph = av.filter.Graph()
        source = graph.add_buffer(template=frame)
        if is_hdr:
            filters = (
                ("zscale", "transfer=linear:npl=100"),
                ("format", "pix_fmts=gbrpf32le"),
                ("tonemap", "tonemap=hable:desat=0"),
                (
                    "zscale",
                    "primaries=bt709:transfer=bt709:matrix=gbr:range=full",
                ),
                ("format", "pix_fmts=rgb24"),
            )
        else:
            filters = (
                (
                    "scale",
                    (
                        "in_color_matrix=bt709:out_color_matrix=bt709:"
                        "in_range=auto:out_range=pc"
                    ),
                ),
                ("format", "pix_fmts=rgb24"),
            )

        nodes = [source]
        try:
            nodes.extend(graph.add(name, args) for name, args in filters)
            nodes.append(graph.add("buffersink"))
            graph.link_nodes(*nodes)
            graph.configure()
        except (av.error.FFmpegError, ValueError) as exc:
            mode = "HDR tone-mapping" if is_hdr else "SDR range normalization"
            raise RuntimeError(
                f"Unable to configure PyAV filters for {mode}. "
                "Verify that the PyAV FFmpeg build includes the required filters."
            ) from exc
        return graph

    def normalize(self, frame: av.VideoFrame, *, is_hdr: bool) -> av.VideoFrame:
        """Return the normalized RGB frame without changing source-frame timing."""
        signature = self._frame_signature(frame) + (is_hdr,)
        if self._graph is None or signature != self._signature:
            self._graph = self._build_graph(frame, is_hdr)
            self._signature = signature

        try:
            self._graph.vpush(frame)
            normalized = self._graph.vpull()
        except (av.error.FFmpegError, ValueError) as exc:
            # Do not silently fall back to an unnormalized RGB conversion.
            self._graph = None
            self._signature = None
            raise RuntimeError("Decoded frame normalization failed.") from exc

        if normalized.format.name != "rgb24":
            raise RuntimeError(
                f"Frame normalization produced {normalized.format.name}, not rgb24."
            )
        return normalized
