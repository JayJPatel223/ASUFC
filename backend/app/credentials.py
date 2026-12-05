"""Single designated staff account; passwords never stored in plaintext."""
import hashlib
import re
import secrets

# hash_password stores 16 random salt bytes and a 32-byte scrypt digest as lowercase hex.
STORED_HASH = re.compile(r"[0-9a-f]{32}:[0-9a-f]{64}")
# Damaged records still cost one scrypt run, so response time does not reveal their state.
PLACEHOLDER_SALT = bytes(16)
DAMAGED_CREDENTIAL = ("Staff sign-in is unavailable because the stored password record is damaged. "
                      "Ask the system operator to reset the staff password.")


def scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def hash_password(password):
    salt=secrets.token_hex(16)
    return salt+":"+scrypt(password,bytes.fromhex(salt)).hex()


def is_valid_hash(stored):
    return isinstance(stored, str) and STORED_HASH.fullmatch(stored) is not None


def verify_password(password,stored):
    """Return False, never raise, for a missing, truncated or otherwise damaged record."""
    if not is_valid_hash(stored):
        scrypt(password, PLACEHOLDER_SALT)
        return False
    salt,digest=stored.split(":")
    return secrets.compare_digest(scrypt(password,bytes.fromhex(salt)).hex(),digest)


def validate_password(password):
    if not 16<=len(password)<=1024 or password.isspace() or password=="replace-with-random-password":
        raise ValueError("Use a unique password of at least 16 characters")
