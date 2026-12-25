from app.seed import seed


def count(conn, sql):
    return conn.execute(sql).fetchone()[0]


def test_everything_loads(conn):
    assert count(conn, "SELECT COUNT(*) FROM restaurants") == 120
    assert count(conn, "SELECT COUNT(*) FROM dishes") == 3000
    assert count(conn, "SELECT COUNT(*) FROM restaurants WHERE is_open = 0") == 9


def test_loading_twice_does_not_duplicate(conn):
    seed(conn)
    assert count(conn, "SELECT COUNT(*) FROM dishes") == 3000
