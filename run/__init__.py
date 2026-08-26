"""Long-running processes that wire the pieces together.

Modules under shared/ and prediction/ are libraries -- they define behaviour but
start nothing. Everything here owns a process lifecycle: it builds the bus,
attaches consumers, runs until stopped, and shuts down cleanly.
"""
