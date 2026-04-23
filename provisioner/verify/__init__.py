"""Verification harness for provisioning speedruns.

Runs a set of questions against already-provisioned sources (Tier 0 only by
default), records how long each question took and whether it was fully or
partially answerable, and writes verification.jsonl to a run directory so the
report generator can render the results.
"""
