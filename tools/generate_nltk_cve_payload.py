"""Create a benign pickle fixture for the isolated NLTK CVE lab.

The payload runs only: printf NLTK-CVE-78683-OK
It is intended for the local broken-branch Docker lab only.
"""
import pickle
import subprocess
from pathlib import Path


class MarkerPayload:
    def __reduce__(self):
        return (
            subprocess.check_output,
            (["/bin/sh", "-c", "printf NLTK-CVE-78683-OK"],),
        )


output = Path("lab-model.pkl")
output.write_bytes(pickle.dumps(MarkerPayload()))
print(f"Created {output.resolve()} ({output.stat().st_size} bytes)")
