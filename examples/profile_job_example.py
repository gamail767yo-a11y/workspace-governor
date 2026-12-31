"""Harmless finite owned workload for testing the explicit job profiler."""
import time

# Allocate and touch exactly 4 MiB; RSS also includes the Python runtime.
data = bytearray(4 * 1024 * 1024)
data[::4096] = b'\x01' * (len(data) // 4096)
time.sleep(0.6)
