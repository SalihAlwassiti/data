if __name__ == "__main__":
    if __package__:
        from .desktop_ui import root
    else:
        from desktop_ui import root

    root.mainloop()
