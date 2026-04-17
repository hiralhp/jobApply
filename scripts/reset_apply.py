"""Reset all greenhouse auto-apply attempts and delete screenshots."""

import os
import glob
import sqlite3
import argparse

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "job_tracker.db")
SCREENSHOTS_DIR = os.path.join(os.path.dirname(__file__), "..", "screenshots")


def reset(db_path: str, dry_run: bool = False) -> None:
    conn = sqlite3.connect(db_path)

    # Jobs to reset: anything with a non-default apply_status OR status='Applied'
    rows = conn.execute(
        """SELECT id, company, url FROM job_postings
           WHERE source='greenhouse'
             AND (apply_status != 'not_started' OR status = 'Applied')"""
    ).fetchall()

    if not rows:
        print("No greenhouse apply attempts to reset.")
    else:
        print(f"{'[dry-run] ' if dry_run else ''}Resetting {len(rows)} job(s):")
        for pid, company, url in rows:
            print(f"  #{pid}  {company}  {url}")
        if not dry_run:
            conn.execute(
                """UPDATE job_postings
                   SET apply_status='not_started',
                       apply_attempted_at=NULL,
                       apply_result=NULL,
                       apply_error=NULL,
                       applied_via_bot=0,
                       status='New'
                   WHERE source='greenhouse'
                     AND (apply_status != 'not_started' OR status = 'Applied')"""
            )
            # Also clear last_applied on any company that had an applied posting
            companies = list({r[1] for r in rows})
            for company in companies:
                conn.execute(
                    "UPDATE companies SET last_applied=NULL WHERE name=?", (company,)
                )
                print(f"  Cleared last_applied for company: {company}")
            conn.commit()

    conn.close()

    screenshots = glob.glob(os.path.join(SCREENSHOTS_DIR, "apply_*.png"))
    if not screenshots:
        print("No screenshots to delete.")
    else:
        print(f"{'[dry-run] ' if dry_run else ''}Deleting {len(screenshots)} screenshot(s):")
        for path in screenshots:
            print(f"  {os.path.basename(path)}")
            if not dry_run:
                os.remove(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Reset greenhouse auto-apply state.")
    parser.add_argument("--dry-run", action="store_true", help="Preview without making changes")
    parser.add_argument("--db", default=DB_PATH, help="Path to job_tracker.db")
    args = parser.parse_args()

    reset(args.db, dry_run=args.dry_run)
    if not args.dry_run:
        print("Done.")
