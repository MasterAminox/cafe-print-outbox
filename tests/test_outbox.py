import pathlib
import tempfile
import unittest
import threading
from outbox import connect, initialize, transaction, enqueue, process_one, recover_interrupted, review_retry, get_job


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.temp.name)/'demo.sqlite'
        self.db = connect(self.path)
        initialize(self.db)
    def tearDown(self):
        self.db.close(); self.temp.cleanup()
    def add(self, key='demo-sale:receipt', kind='customer', printer='virtual', payload='DEMO: Tea', width=42):
        with transaction(self.db):
            return enqueue(self.db,key,kind,printer,payload,width)
    def test_atomic_rollback(self):
        with self.assertRaises(RuntimeError):
            with transaction(self.db):
                enqueue(self.db,'rolled','customer','virtual','sample')
                raise RuntimeError('checkout rolled back')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM print_jobs').fetchone()[0],0)
    def test_requires_transaction(self):
        with self.assertRaises(RuntimeError): enqueue(self.db,'x','customer','p','x')
    def test_idempotent(self):
        self.assertEqual(self.add(),self.add())
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM print_jobs').fetchone()[0],1)
    def test_conflict(self):
        self.add()
        with self.assertRaises(ValueError): self.add(payload='different')
    def test_two_independent_slips(self):
        self.add(); self.add('demo-sale:prep','preparation')
        seen=[]
        while process_one(self.db,lambda printer,payload,width: seen.append(payload) or 'driver-1'): pass
        self.assertEqual(len(seen),2)
    def test_driver_success(self):
        j=self.add(); self.assertEqual(process_one(self.db,lambda *_:'job-123'),j)
        self.assertEqual(get_job(self.db,j)['state'],'submitted')
        self.assertEqual(get_job(self.db,j)['attempts'],1)
        self.assertIsNone(process_one(self.db,lambda *_:self.fail('duplicate submission')))
    def test_ambiguous_is_not_retried(self):
        j=self.add()
        def timeout(*_): raise TimeoutError('could have printed')
        process_one(self.db,timeout)
        self.assertEqual(get_job(self.db,j)['state'],'unknown')
        self.assertIsNone(process_one(self.db,lambda *_:self.fail('unsafe retry')))
    def test_blank_driver_result(self):
        j=self.add(); process_one(self.db,lambda *_:None)
        self.assertEqual(get_job(self.db,j)['state'],'unknown')
    def test_configuration(self):
        j=self.add(printer=''); self.assertIsNone(process_one(self.db,lambda *_:self.fail()))
        self.assertEqual(get_job(self.db,j)['state'],'unconfigured')
        review_retry(self.db,j,'virtual',checked_physical_output=True)
        sent=[]; process_one(self.db,lambda p,t,w:sent.append(t) or 'ok')
        self.assertEqual(sent,['DEMO: Tea'])
    def test_review_required(self):
        j=self.add(); process_one(self.db,lambda *_:0)
        with self.assertRaises(ValueError): review_retry(self.db,j,'virtual')
        review_retry(self.db,j,'virtual',checked_physical_output=True)
        sent=[]; process_one(self.db,lambda p,t,w:sent.append(t) or 'ok')
        self.assertEqual(sent,['DUPLICATE / REVIEWED RETRY\nDEMO: Tea'])
        self.assertEqual(get_job(self.db,j)['payload'],'DEMO: Tea')
    def test_crash_recovery(self):
        j=self.add(); self.db.execute("UPDATE print_jobs SET state='dispatching' WHERE id=?",(j,))
        self.assertEqual(recover_interrupted(self.db),1)
        self.assertEqual(get_job(self.db,j)['state'],'unknown')
    def test_parallel_claims(self):
        for i in range(12): self.add(str(i))
        seen=[]; errors=[]; lock=threading.Lock()
        def worker():
            db=connect(self.path)
            try:
                def submit(p,t,w):
                    with lock: seen.append(t)
                    return 'ok'
                while process_one(db,submit): pass
            except Exception as exc: errors.append(exc)
            finally: db.close()
        workers=[threading.Thread(target=worker) for _ in range(3)]
        for w in workers:w.start()
        for w in workers:w.join()
        self.assertEqual(errors,[]);self.assertEqual(len(seen),12)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM print_jobs WHERE state='submitted' AND attempts=1").fetchone()[0],12)
    def test_reject_invalid_fields(self):
        for kwargs in ({'key':''},{'kind':'nonsense'},{'payload':''},{'width':23},{'width':81}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):self.add(**kwargs)
    def test_submitted_cannot_retry(self):
        j=self.add();process_one(self.db,lambda *_:'ok')
        with self.assertRaises(ValueError): review_retry(self.db,j,'virtual',checked_physical_output=True)


if __name__=='__main__':unittest.main()
