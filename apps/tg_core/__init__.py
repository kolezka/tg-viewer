"""Public read-only operations for parsed Telegram exports."""
from .forensics import build_forensic_index, extract_file_id_from_filename

__all__ = ["build_forensic_index", "extract_file_id_from_filename"]
