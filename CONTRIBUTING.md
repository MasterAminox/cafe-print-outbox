# Contributing

Please start by describing a real printing or queueing problem, the platform and printer driver, and steps to reproduce. Use synthetic sample receipts only. Do not attach databases, logs with employee/customer details, access credentials or business records.

1. Create a narrowly scoped change.
2. Add a test that fails before the fix when possible.
3. Run `python -m unittest discover -s tests -v` and `python examples/demo.py`.
4. Describe what changed, test coverage, platform limitations, and risks to duplicate printing or data integrity.

Review priorities: correct transactional behavior, no automatic retry of uncertain submissions, backward compatibility, and clear operator-facing status. Do not claim a driver submission proves physical printing. Use [issues](https://github.com/MasterAminox/cafe-print-outbox/issues) for reproducible bugs and pull requests for tested changes.
