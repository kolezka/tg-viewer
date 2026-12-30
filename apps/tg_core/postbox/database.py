"""Open a Telegram Postbox SQLCipher database."""

import sys


def open_database(db_path: str, db_key: bytes, db_salt: bytes, verbose: bool = True):
    """Open a Telegram SQLCipher database with proper PRAGMA settings."""
    try:
        import sqlcipher3
    except ImportError:
        print("ERROR: sqlcipher3 required. Install with: uv sync --locked")
        sys.exit(1)

    hex_key = (db_key + db_salt).hex()
    pragma_key = f"x'{hex_key}'"

    conn = sqlcipher3.connect(db_path)

    # MUST set cipher_default_plaintext_header_size BEFORE the key
    conn.execute("PRAGMA cipher_default_plaintext_header_size = 32")

    # Set key in raw mode (key + salt = 48 bytes = 96 hex chars)
    conn.execute(f'PRAGMA key = "{pragma_key}"')

    # Post-key settings from Telegram source
    conn.execute("PRAGMA cipher_memory_security = OFF")

    # Verify connection works
    try:
        cursor = conn.execute("SELECT count(*) FROM sqlite_master")
        table_count = cursor.fetchone()[0]
        if verbose:
            print(f"  Database opened successfully! {table_count} objects in schema.")
        return conn
    except Exception as e:
        conn.close()
        raise RuntimeError(f"Failed to decrypt database: {e}")
