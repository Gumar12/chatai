import subprocess
import sys
from pathlib import Path

SCRIPTS = [
    "seed_doctors.py",
    "seed_clinic_schedule.py",
    "seed_services.py",
    "seed_characters.py",
    "seed_rag_documents.py",
]


def main():
    scripts_dir = Path(__file__).resolve().parent
    for script in SCRIPTS:
        print(f"\n=== Running {script} ===")
        result = subprocess.run(
            [sys.executable, str(scripts_dir / script)],
            check=False,
        )
        if result.returncode != 0:
            print(f"FAILED: {script} (exit {result.returncode})")
            sys.exit(result.returncode)
    print("\n=== All seed scripts completed ===")


if __name__ == "__main__":
    main()
