"""MCP layer, the only interface between the harness and the memory.

This module re-exports nothing. An import here would load MongoDB, Prefect and
Opik for every submodule, including the **Session-end hook**, which depends
only on ``fastmcp`` and ``pydantic``.
"""
