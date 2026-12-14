"""Safe database contention diagnostics; never retry an entire operation."""
import sqlite3

BUSY_MESSAGE = '数据库写入繁忙，等待其他操作释放写入锁后仍未成功。'
BUSY_ACTION = '请等待其他操作结束后重新检查能否继续；检查通过后，可从原任务的检查点继续。'


def is_busy(error):
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, 'sqlite_errorcode', 0) or 0
    return (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or any(
        text in str(error).lower() for text in
        ('database is locked', 'database table is locked', 'database schema is locked', 'database is busy'))


def busy_detail():
    return {'code': 'DATABASE_BUSY', 'message': BUSY_MESSAGE,
            'suggestion': BUSY_ACTION, 'retryable': True}
