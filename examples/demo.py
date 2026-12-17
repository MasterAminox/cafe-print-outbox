"""A virtual checkout with one lost acknowledgement and no duplicate ticket."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cafe_print_outbox as queue


def demo(path):
    db = queue.connect(path)
    paper = []

    def virtual_printer(printer, payload, width):
        paper.append((printer, payload))
        print(f"{printer} ({width} columns)\n{payload}\n")
        if printer == "Kitchen":
            raise TimeoutError("Lost acknowledgement after printing")
        return len(paper)

    try:
        queue.initialize(db)
        db.execute("CREATE TABLE sales(id TEXT PRIMARY KEY, total_cents INTEGER)")
        with queue.transaction(db):
            db.execute("INSERT INTO sales VALUES (?, ?)", ("demo-1", 1000))
            receipt = queue.enqueue(db, "demo-1:receipt", "customer", "Front",
                                    "DEMO 1 | Tea x 1 | Total 10.00")
            prep = queue.enqueue(db, "demo-1:prep", "preparation", "Kitchen",
                                 "DEMO 1 | Prepare tea x 1")
        while queue.process_one(db, virtual_printer) is not None:
            pass
        print("Customer receipt:", queue.get_job(db, receipt)["state"])
        print("Kitchen slip:", queue.get_job(db, prep)["state"])
        # The demo can inspect fake paper. A real operator must check the device.
        if ("Kitchen", "DEMO 1 | Prepare tea x 1") in paper:
            queue.confirm_printed(db, prep, checked_physical_output=True)
        print("After checking paper:", queue.get_job(db, prep)["state"])
        assert queue.process_one(db, virtual_printer) is None
        assert len(paper) == 2 and not queue.pending_review(db)
        print("One sale, two slips, zero automatic reprints.")
    finally:
        db.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        demo(Path(directory) / "demo.sqlite")
