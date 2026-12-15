"""Constants shared by the sandbox parent and child (stdlib only)."""

EXIT_OK = 0
EXIT_REJECTED = 3
EXIT_UNREADABLE = 4

INPUT_NAME = "input.bin"
MANIFEST_NAME = "manifest.json"
ERROR_NAME = "error.json"
PAGE_NAME_FORMAT = "page_{:03d}.png"

MAX_MANIFEST_BYTES = 20 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_WORDS_PER_PAGE = 100_000
MAX_WORD_LENGTH = 200
MAX_CHARS_PER_PAGE = 200_000

KNOWN_LIMITS = frozenset({"cpu", "core", "open_files", "file_size", "address_space"})
