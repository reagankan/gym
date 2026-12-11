def get_notes():
    # Imported lazily: macnotesapp is macOS-only, and main.py is also imported on Linux
    # (the Oracle server, and `--process-cache` / `--predict` runs) where Notes isn't needed.
    from macnotesapp import NotesApp

    notesapp = NotesApp()
    notes = notesapp.notes()
    return notes
