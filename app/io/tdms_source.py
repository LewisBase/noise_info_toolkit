# -*- coding: utf-8 -*-
"""Lazy TDMS channel reader used by the streaming pipeline."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

import numpy as np

from app.domain.calibration import Calibration


def _first(props: dict, *names: str, default=None):
    lower = {str(k).lower(): v for k, v in props.items()}
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return default


def _to_utc(value: Any, fallback: Path) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(
            tzinfo=timezone.utc)
    if isinstance(value, np.datetime64):
        return value.astype("datetime64[us]").astype(datetime).replace(
            tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(
                tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback.stat().st_mtime, tz=timezone.utc)


_FILENAME_CHANNEL = re.compile(r"^(CH\d+|MIC\d+)(?=$|[_-])", re.IGNORECASE)


def filename_channel(path: str | Path) -> str | None:
    """Return the recorder channel encoded in the file name, if any.

    Field recorders often write one TDMS file per physical channel and use the
    same internal group/channel name (for example ``Microphone``) in every
    file: ``CH1_20261205_152250.tdms`` and ``CH2_20261205_152251.tdms``.
    The file-name prefix is the only channel discriminator in that case.
    """
    match = _FILENAME_CHANNEL.match(Path(path).stem)
    return match.group(1).upper() if match else None


class TdmsChannelSource:
    """Read one TDMS group/channel in 10 s windows without whole-file loading."""

    @staticmethod
    def list_channels(path: str | Path) -> list[str]:
        """Return channel names across all groups (lazy import of nptdms)."""
        from nptdms import TdmsFile
        with TdmsFile.open(str(path)) as tdms:
            channels = [c for group in tdms.groups() for c in group.channels()]
            counts = Counter(c.name for c in channels)
            # Only qualify ambiguous names, preserving existing calibration keys.
            return [str(c.path if counts[c.name] > 1 else c.name) for c in channels]

    @staticmethod
    def channel_plan(path: str | Path) -> list[tuple[str, str]]:
        """Return ``(logical_channel, internal_channel)`` pairs for a file."""
        internal = TdmsChannelSource.list_channels(path)
        if not internal:
            return [("CH1", "CH1")]
        prefix = filename_channel(path)
        if prefix:
            if len(internal) == 1:
                return [(prefix, internal[0])]
            return [(f"{prefix}:{name}", name) for name in internal]
        return [(name, name) for name in internal]

    def __init__(self, path: str | Path, group: Optional[str] = None,
                 channel: Optional[str] = None, tdms_file: Any = None,
                 fallback_fs: Optional[int] = None):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        if tdms_file is None:
            from nptdms import TdmsFile
            tdms_file = TdmsFile.open(str(self.path))
        self._tdms = tdms_file
        try:
            groups = list(self._tdms.groups())
            if not groups:
                raise ValueError(f"no groups in TDMS file: {self.path}")
            candidates = [(g, c) for g in groups if group is None or g.name == group
                          for c in g.channels()]
            if channel is not None:
                candidates = [(g, c) for g, c in candidates
                              if c.name == channel or getattr(c, "path", None) == channel]
            if not candidates or (channel is not None and len(candidates) != 1):
                raise ValueError(f"missing or ambiguous TDMS channel {channel!r} in {self.path}")
            self.group, self.channel = candidates[0]
            self.properties = dict(
                getattr(self.channel, "properties", {}) or {})
            self.channel_name = str(getattr(self.channel, "name",
                                           channel or "CH1"))
            try:
                self.fs = self._read_sample_rate(self.properties)
                self.sample_rate_estimated = False
            except ValueError:
                if fallback_fs is None:
                    raise
                if int(fallback_fs) <= 0:
                    raise
                self.fs = int(fallback_fs)
                self.sample_rate_estimated = True
            self.start_utc = _to_utc(
                _first(self.properties, "wf_start_time", "WF_Start_Time"),
                self.path)
            self.unit = str(_first(
                self.properties, "unit_string", "NI_UnitDescription", "Units",
                default=""))
            self.total = int(len(self.channel))
        except Exception:
            # A corrupt/unsupported file must not leak an open TDMS handle.
            close = getattr(tdms_file, "close", None)
            if callable(close):
                close()
            raise

    @staticmethod
    def _read_sample_rate(props: dict) -> int:
        increment = _first(props, "wf_increment", "WF_Increment")
        if increment is not None:
            try:
                value = 1.0 / float(increment)
                if np.isfinite(value) and value > 0:
                    return int(round(value))
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        for name in ("SampleRate", "sample_rate", "NI_Sample_Rate"):
            value = _first(props, name)
            if value is not None:
                try:
                    value = float(value)
                    if np.isfinite(value) and value > 0:
                        return int(round(value))
                except (TypeError, ValueError):
                    pass
        raise ValueError(
            f"cannot determine sample rate for {Path(props.get('file', 'TDMS'))}; "
            "refusing to guess 44100")

    def calibration(self) -> Calibration:
        return Calibration.from_tdms_properties(self.properties)

    def iter_windows(self, window_s: float = 10.0
                     ) -> Iterator[tuple[np.ndarray, datetime, float]]:
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        step = max(1, int(round(self.fs * window_s)))
        for offset in range(0, self.total, step):
            length = min(step, self.total - offset)
            raw = self.channel.read_data(offset, length, scaled=True)
            timestamp = self.start_utc + timedelta(seconds=offset / self.fs)
            yield np.asarray(raw, dtype=np.float64), timestamp, length / self.fs

    def close(self) -> None:
        close = getattr(self._tdms, "close", None)
        if callable(close):
            close()

    def __enter__(self) -> "TdmsChannelSource":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
