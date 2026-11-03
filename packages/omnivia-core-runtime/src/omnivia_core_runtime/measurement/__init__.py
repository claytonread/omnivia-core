"""Read-only measurement over an existing OmniVia Core workspace database.

The first (and, for now, only) report is A4: what the durable Chat records say
about turn time, queue time, tool calls, output size, retries, terminal states
and concurrency -- and, just as importantly, what they cannot say. See
``omnivia_core_runtime.measurement.a4`` for the extractor, its report shape and
the reasons each dimension is or is not measurable.

There is no write path in this package. Every open goes through the runtime's
``OpenMode.READ_ONLY`` (``file:...?mode=ro`` plus ``PRAGMA query_only=ON``).
"""

from __future__ import annotations

__all__: list[str] = []
