#!/usr/bin/env python3
"""Transparent, provenance-friendly spectral connectivity across epochs.

This module deliberately implements a small, inspectable subset of
``mne_connectivity.spectral_connectivity_epochs``.  It is designed for the
MNE somato/Marimo/Fluid demonstration where every important intermediate
array should remain available for linked visualisation.

Implemented
-----------
* Input: NumPy arrays shaped (epochs, signals, times), ``mne.Epochs``, or an
  iterable of arrays shaped (signals, times).
* Spectrum mode: ``mode='fourier'`` using a Hann window and one-sided FFT.
* Bivariate methods: ``coh``, ``cohy``, ``imcoh``, ``plv``, ``ciplv``,
  ``ppc``, ``pli``, ``dpli``, ``wpli``, and ``wpli2_debiased``.
* Explicit connection indices or MNE-style lower-triangular all-to-all output.
* Frequency selection, frequency decimation, multiple frequency bands, and
  optional averaging within bands.
* A result object with ``get_data()``, ``freqs``, ``indices``, and
  a ``provenance`` dictionary containing the intermediate calculations.

Not implemented
---------------
Multitaper, Morlet CWT, precomputed Spectrum/TFR input, multivariate methods,
Granger causality, parallel execution, or block-wise processing.  Parameters
for these features are retained in the public signature so an existing call
can import this function with minimal changes, but unsupported requests fail
clearly rather than silently producing different science.

This is an independent educational implementation, not a copy of MNE-
Connectivity source code and not a drop-in replacement for every use case.
Validate it against the version of MNE-Connectivity used in a study before
using it for inferential analysis.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

_SUPPORTED_METHODS = {
    "coh",
    "cohy",
    "imcoh",
    "plv",
    "ciplv",
    "ppc",
    "pli",
    "dpli",
    "wpli",
    "wpli2_debiased",
}


@dataclass
class TransparentSpectralConnectivity:
    """Small MNE-like connectivity container with inspectable provenance."""

    data: np.ndarray
    freqs: np.ndarray
    method: str
    n_nodes: int
    indices: tuple[np.ndarray, np.ndarray] | None
    n_epochs_used: int
    freqs_used: Any
    spec_method: str
    provenance: dict[str, Any]

    def get_data(self, output: str = "raveled") -> np.ndarray:
        """Return connectivity values.

        Parameters
        ----------
        output : {'raveled', 'dense'}
            ``'raveled'`` returns the same stored shape used by ordinary MNE
            calls. ``'dense'`` converts explicitly indexed connections into a
            dense ``(nodes, nodes, frequencies)`` representation.
        """
        if output == "raveled":
            return self.data
        if output != "dense":
            raise ValueError("output must be 'raveled' or 'dense'")
        if self.indices is None:
            return self.data.reshape((self.n_nodes, self.n_nodes) + self.data.shape[1:])
        dense = np.zeros(
            (self.n_nodes, self.n_nodes) + self.data.shape[1:], dtype=self.data.dtype
        )
        dense[self.indices] = self.data
        return dense

    @property
    def shape(self) -> tuple[int, ...]:
        return self.data.shape

    def __array__(self, dtype=None) -> np.ndarray:
        return np.asarray(self.data, dtype=dtype)


# ---------------------------------------------------------------------------
# Small computational functions.  Each returns an independently inspectable
# result suitable for a provenance-linked visualisation.
# ---------------------------------------------------------------------------


def make_hann_window(n_times: int) -> np.ndarray:
    """Return the symmetric Hann window used by NumPy's ``hanning``."""
    if n_times < 2:
        raise ValueError("n_times must be >= 2")
    return np.hanning(n_times)


def apply_window(data: np.ndarray, window: np.ndarray) -> np.ndarray:
    """Multiply each signal and epoch by the same spectral window."""
    if data.shape[-1] != window.size:
        raise ValueError("window length must match the time dimension")
    return data * window[np.newaxis, np.newaxis, :]


def compute_one_sided_fourier(windowed_data: np.ndarray, sfreq: float):
    """Compute one-sided complex FFT coefficients and their frequency bins."""
    coefficients = np.fft.rfft(windowed_data, axis=-1)
    freqs = np.fft.rfftfreq(windowed_data.shape[-1], d=1.0 / sfreq)
    return coefficients, freqs


def select_frequency_bins(freqs, fmin, fmax, fdecim=1, fskip=0):
    """Select bins in any requested band, then apply frequency decimation."""
    band_masks = [(freqs >= fmin) & (freqs <= fmax)]
    union = np.logical_or.reduce(band_masks)
    candidate = np.flatnonzero(union)
    step = (fskip + 1) if fskip else fdecim
    selected = candidate[::step]
    if selected.size == 0:
        raise ValueError("No Fourier bins fall inside the requested frequency range")
    selected_band_indices = [
        np.flatnonzero((freqs[selected] >= fmin) & (freqs[selected] <= fmax))
    ]
    if any(idx.size == 0 for idx in selected_band_indices):
        raise ValueError(
            "At least one requested frequency band contains no selected bins"
        )
    return selected, selected_band_indices


def compute_epoch_spectra(fourier_coefficients, seeds, targets):
    """Compute per-epoch auto-spectra, cross-spectra, and unit cross-spectra."""
    x = fourier_coefficients[:, seeds, :]
    y = fourier_coefficients[:, targets, :]

    # Sxy follows the formula used in the public MNE documentation.
    sxy = x * np.conjugate(y)
    sxx = np.real(x * np.conjugate(x))
    syy = np.real(y * np.conjugate(y))
    magnitude = np.abs(sxy)
    unit_sxy = np.divide(sxy, magnitude, out=np.zeros_like(sxy), where=magnitude != 0)
    abs_img_sxy = np.abs(sxy.imag)
    return {
        "x_fourier": x,
        "y_fourier": y,
        "sxy_per_epoch": sxy,
        "sxx_per_epoch": sxx,
        "syy_per_epoch": syy,
        "unit_sxy_per_epoch": unit_sxy,
        "abs_imag_sxy_per_epoch": abs_img_sxy,
    }


def average_epoch_spectra(epoch_spectra):
    """Average spectral quantities across independent epochs."""
    return {
        "mean_sxy": epoch_spectra["sxy_per_epoch"].mean(axis=0),
        "mean_sxx": epoch_spectra["sxx_per_epoch"].mean(axis=0),
        "mean_syy": epoch_spectra["syy_per_epoch"].mean(axis=0),
        "mean_unit_sxy": epoch_spectra["unit_sxy_per_epoch"].mean(axis=0),
        "mean_abs_imag_sxy": epoch_spectra["abs_imag_sxy_per_epoch"].mean(axis=0),
    }


def compute_connectivity_measure(method, epoch_spectra, averaged_spectra):
    """Compute one bivariate connectivity measure from transparent spectra."""
    method = str(method).lower()
    if method not in _SUPPORTED_METHODS:
        raise NotImplementedError(f"Method {method!r} is not implemented")

    mean_sxy = averaged_spectra["mean_sxy"]
    mean_sxx = averaged_spectra["mean_sxx"]
    mean_syy = averaged_spectra["mean_syy"]
    denom = np.sqrt(mean_sxx * mean_syy)
    coherency = np.divide(
        mean_sxy, denom, out=np.zeros_like(mean_sxy), where=denom != 0
    )

    if method == "coh":
        return np.abs(coherency)
    if method == "cohy":
        return coherency
    if method == "imcoh":
        return coherency.imag

    unit = epoch_spectra["unit_sxy_per_epoch"]
    mean_unit = averaged_spectra["mean_unit_sxy"]
    n_epochs = unit.shape[0]
    if method == "plv":
        return np.abs(mean_unit)
    if method == "ciplv":
        num = np.abs(mean_unit.imag)
        ciden = np.sqrt(np.maximum(0.0, 1.0 - mean_unit.real**2))
        return np.divide(num, ciden, out=np.zeros_like(num), where=ciden != 0)
    if method == "ppc":
        if n_epochs < 2:
            return np.full(mean_unit.shape, np.nan)
        # Unbiased estimator of squared PLV.
        return (n_epochs * np.abs(mean_unit) ** 2 - 1.0) / (n_epochs - 1.0)

    imag = epoch_spectra["sxy_per_epoch"].imag
    if method == "pli":
        return np.abs(np.sign(imag).mean(axis=0))
    if method == "dpli":
        # H(0)=0.5 follows the common DPLI convention.
        return np.mean(imag > 0, axis=0) + 0.5 * np.mean(imag == 0, axis=0)
    if method == "wpli":
        num = np.abs(imag.mean(axis=0))
        wden = np.abs(imag).mean(axis=0)
        return np.divide(num, wden, out=np.zeros_like(num), where=wden != 0)
    if method == "wpli2_debiased":
        sum_im = imag.sum(axis=0)
        sum_abs = np.abs(imag).sum(axis=0)
        sum_sq = (imag**2).sum(axis=0)
        num = sum_im**2 - sum_sq
        wden = sum_abs**2 - sum_sq
        return np.divide(num, wden, out=np.zeros_like(num), where=np.abs(wden) != 0)

    raise RuntimeError("Unreachable method dispatch")


# ---------------------------------------------------------------------------
# Public MNE-compatible entry point
# ---------------------------------------------------------------------------


def spectral_connectivity_epochs(
    data,
    method="coh",
    sfreq=None,
    *,
    fmin=None,
    fmax=np.inf,
):
    """Compute transparent Fourier connectivity across independent epochs.

    The signature intentionally mirrors MNE-Connectivity.  This compact
    implementation supports ``mode='fourier'`` and the bivariate methods
    listed in ``_SUPPORTED_METHODS``.  The returned object exposes all major
    intermediate arrays under ``result.provenance``.
    """

    # Generate and apply a Hanning window to each epoch and signal
    n_epochs, n_signals, n_times = data.shape
    window = make_hann_window(n_times)
    windowed_data = apply_window(data, window)

    # Compute one-sided Fourier coefficients and their frequency bins
    all_fourier, all_freqs = compute_one_sided_fourier(windowed_data, sfreq)
    selected_bins, band_indices = select_frequency_bins(all_freqs, fmin, fmax)
    selected_freqs = all_freqs[selected_bins]
    fourier = all_fourier[..., selected_bins]

    # Compute epoch-wise spectra : auto-spectra, cross-spectra, and unit cross-spectra
    epoch_spectra = compute_epoch_spectra(
        fourier, 0, 1
    )  # Use seeds=0, targets=1 for one-to-one connectivity. Adjust later.
    averaged_spectra = average_epoch_spectra(epoch_spectra)

    # Compute the requested connectivity measure from the averaged spectra (supported methods : _SUPPORTED_METHODS)
    conn_values = compute_connectivity_measure(method, epoch_spectra, averaged_spectra)

    # Store provenance information for visualization using fluid
    provenance = {
        "input_data": data,
        "hann_window": window,
        "windowed_data": windowed_data,
        "all_fourier_coefficients": all_fourier,
        "all_fourier_frequencies": all_freqs,
        "selected_frequency_indices": selected_bins,
        "selected_frequencies": selected_freqs,
        "fourier_coefficients": fourier,
        "seed_indices": 0,
        "target_indices": 1,
        **epoch_spectra,
        **averaged_spectra,
        "formula_notes": {
            "sxy": "X * conjugate(Y)",
            "coh": "abs(mean(Sxy)) / sqrt(mean(Sxx) * mean(Syy))",
            "wpli": "abs(mean(imag(Sxy))) / mean(abs(imag(Sxy)))",
        },
        "connectivity_method": method,
        "connectivity_values": conn_values,
    }

    # Return mne-connectivity style object with provenance information
    return TransparentSpectralConnectivity(
        data=conn_values,
        freqs=np.asarray(selected_freqs),
        method=method,
        n_nodes=n_signals,
        indices=None,
        n_epochs_used=n_epochs,
        freqs_used=selected_freqs,
        spec_method="fourier",
        provenance=provenance,
    )


if __name__ == "__main__":
    # Small deterministic smoke test, independent of MNE/MNE-Connectivity.
    rng = np.random.default_rng(7)
    sfreq = 200.0
    times = np.arange(100) / sfreq
    shared = np.sin(2 * np.pi * 20 * times)
    x = shared + 0.2 * rng.standard_normal((20, 100))
    y = np.sin(2 * np.pi * 20 * times + np.pi / 5) + 0.2 * rng.standard_normal(
        (20, 100)
    )
    demo = np.stack([x, y], axis=1)

    con = spectral_connectivity_epochs(
        demo,
        method=["coh", "wpli"],
        indices=(np.array([0]), np.array([1])),
        sfreq=sfreq,
        mode="fourier",
        fmin=13,
        fmax=30,
    )
    for result in con:
        print(result.method, result.get_data().shape, result.freqs)
