"""Asking for a cluster someone else registered, and answering.

`holders` decides who may answer, `requests` changes a request, `listing` reads both sides, `delivery`
speaks to OrcaHub and `sweeper` keeps at it until the request is settled. A View Only grant is read by
core/view_only.py.
"""
