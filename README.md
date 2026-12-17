# Café Print Outbox

When a kitchen printer goes silent, a second ticket can mean a second meal. This Python library saves each slip in the same SQLite transaction as the sale, sends the slip after checkout, and leaves uncertain outcomes for an operator to review.

Use it for a local POS where customer receipts and kitchen orders can have different destinations. It has no runtime dependencies beyond Python and SQLite. Bring your own printer adapter.

## Run the virtual checkout

From the project root, run these commands.

```sh
python examples/demo.py
python -m unittest discover -s tests -v
```

The demo records one sale. The front printer acknowledges a receipt. The virtual kitchen printer produces a slip and then times out. The operator finds the slip and closes the job without reprinting it. Everything runs in a temporary directory.

## Add the queue to a checkout

Install from the source directory with `python -m pip install .`, or copy `cafe_print_outbox.py` into your project. The installable module is `cafe_print_outbox`. The source tree keeps `outbox.py` for the original preview's imports.

```python
import cafe_print_outbox as queue

db = queue.connect("demo.sqlite")
queue.initialize(db)
db.execute("CREATE TABLE IF NOT EXISTS sales(id TEXT PRIMARY KEY, total_cents INTEGER)")
with queue.transaction(db):
    db.execute("INSERT INTO sales VALUES (?, ?)", ("sale-17", 1000))
    queue.enqueue(db, "sale-17:customer", "customer", "Front", "Tea    10.00")
    queue.enqueue(db, "sale-17:prep", "preparation", "Kitchen", "Tea x 1")
db.close()
```

Use a fresh sale ID for each purchase. Keep the same key for every replay of the same slip. Reusing a key with a changed kind, payload or width raises an error. A repeated request cannot silently redirect the original slip. Your checkout still needs its own sale deduplication rule.

## Dispatch and review

```python
import cafe_print_outbox as queue

def simulate(printer, payload, width):
    print(printer, payload, width)
    return "virtual-1"

db = queue.connect("demo.sqlite")
while queue.process_one(db, simulate) is not None:
    pass
print(queue.pending_review(db))
db.close()
```

Each worker opens a separate connection. The queue claims one job at a time, then releases the database lock before calling the adapter. A worker returns a job ID even if printing fails. Inspect `get_job(db, job_id)` for its status.

| Status | Operator action |
| --- | --- |
| queued | Let a worker pick up the job. |
| dispatching | Wait for the active worker. |
| submitted | The driver acknowledged the job. Physical delivery remains unverified. |
| unconfigured | Select a printer and check the order before authorizing dispatch. |
| unknown | Check the printer, spooler and paper before deciding. |
| confirmed | An operator located the printed slip. The job is closed. |

After a crash, stop **all** workers before calling `recover_interrupted(db)`. Start the workers again only after recovery completes. Running recovery while a device is printing can cause a duplicate.

For a job with an unknown outcome, choose **one** action.

- If you found the paper, call `confirm_printed(db, job_id, checked_physical_output=True)`. The confirmation timestamp is stored separately from the driver's outcome.
- If you verified a retry is needed, call `review_retry(db, job_id, "Kitchen", checked_physical_output=True)`. Each retry of an uncertain job carries a duplicate label. The original payload stays unchanged.
- If the device may still print, leave the job under review.

## Adapter contract

Return a positive integer or a short ASCII job identifier such as `spool-42`. Text identifiers must begin with an alphanumeric character and contain only letters, digits, dots, underscores, colons or hyphens. The limit is 128 characters. Numeric IDs must be positive integers. Raise an exception on errors or timeouts. Never return a status message in place of an ID. The queue stores the exception class and omits the driver message.

## Scope and testing

The host application controls operator permissions, audit records and retention. SQLite stores the receipt text in plain form. Use a protected local disk and synthetic examples in public issues. Keep printers and databases out of shared test environments. No queue can guarantee exactly one physical print when a printer loses its acknowledgement.

The release candidate was tested locally on Linux with Python 3.12 and 3.13. The test suite includes a subprocess crash, three concurrent workers, a deferred database constraint failure and a schema upgrade. The Python 3.8 target, Windows drivers and physical printers still need independent checks. See [contributing](CONTRIBUTING.md) and [security](SECURITY.md).

## License

Café Print Outbox is available under the [MIT License](LICENSE).
