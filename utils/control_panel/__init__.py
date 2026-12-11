"""The QA control panel behind scripts/control_panel.py (see its docstring).

settings      paths, limits, the repo commands a job may run and the option catalogs the page offers
jobs          Step / Job and the JobRunner that persists them and runs their steps one job at a time
job_builders  turns a page request (kind, env, options) into a Job — the only place options are validated
manifests     the deliverable manifests the generation runs write and the collector reads
server        the HTTP routes and serve()
"""
