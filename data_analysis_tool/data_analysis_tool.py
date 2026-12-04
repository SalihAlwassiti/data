if __name__ == "__main__":
    if __package__:
        from .desktop_ui import main
    else:
        from pathlib import Path
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from data_analysis_tool.desktop_ui import main

    main()
