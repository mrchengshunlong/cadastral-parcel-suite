"""Batch interpolation on unchanged source segments using cumulative lengths."""
import numpy as np


class ArcLengthIndex:
    def __init__(self, coordinates):
        xy = np.asarray(coordinates, dtype=float)[:, :2]
        vectors = np.diff(xy, axis=0)
        lengths = np.sqrt(np.sum(vectors * vectors, axis=1))
        ends = np.cumsum(lengths)
        positive = lengths > 0
        self.starts = xy[:-1][positive]
        self.vectors = vectors[positive]
        self.lengths = lengths[positive]
        self.ends = ends[positive]
        self.offsets = np.concatenate(([0.0], ends[:-1]))[positive]
        self.total = float(ends[-1]) if len(ends) else 0.0
        self.vertex_stations = {}
        for point, station in zip(xy, np.concatenate(([0.0], ends))):
            self.vertex_stations.setdefault(tuple(point), float(station))

    def interpolate(self, distances):
        """Return Nx2 coordinates at absolute stations, including both endpoints."""
        values = np.asarray(distances, dtype=float)
        if not self.total or not np.all(np.isfinite(values)) or np.any(values < 0) or np.any(values > self.total):
            raise ValueError('stations must lie on a nonzero finite line')
        indices = np.minimum(np.searchsorted(self.ends, values, side='left'), len(self.ends) - 1)
        fractions = (values - self.offsets[indices]) / self.lengths[indices]
        return self.starts[indices] + self.vectors[indices] * fractions[..., None]
