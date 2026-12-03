"""Deterministic dataset builders for the ChemEx benchmark.

Each module here turns an external corpus into a *local-only* fixture line plus the public, hash-only
metadata that may ship. The builders never invent chemistry: every gold value is derived verbatim from
a human annotation or a verbatim source cell.
"""
