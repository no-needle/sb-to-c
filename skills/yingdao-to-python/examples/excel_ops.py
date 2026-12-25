"""Isolated .xlsx operations. Do not overwrite or close external applications."""
from io import BytesIO
from pathlib import Path
from openpyxl import load_workbook


class Workbook:
    def __init__(self, ctx, path):
        self.source = Path(path).resolve(strict=True)
        if self.source.suffix.lower() != ".xlsx":
            raise ValueError("Only .xlsx workbooks are supported")
        self.book = load_workbook(self.source, data_only=False, keep_links=False)
        self.output_dir = getattr(ctx, "excel_output", None)
        self.dirty = False
        self.last_saved = None
        ctx.workbooks.append(self)

    def sheet(self, name):
        if self.book is None:
            raise ValueError("Workbook already closed")
        return self.book[name] if name else self.book.active

    def read(self, name):
        return [list(row) for row in self.sheet(name).values]

    def count(self, name):
        return self.sheet(name).max_row

    def append(self, name, rows):
        if not isinstance(rows, (list, tuple)) or not all(isinstance(row, (list, tuple)) for row in rows):
            raise ValueError("Expected a two-dimensional array")
        sheet = self.sheet(name)
        for row in rows:
            sheet.append(list(row))
            for index, value in enumerate(row, 1):
                if isinstance(value, str) and value.startswith("="):
                    sheet.cell(sheet.max_row, index).data_type = "s"
        self.dirty = self.dirty or bool(rows)

    def save(self, close=False):
        if self.book is None:
            raise ValueError("Workbook already closed")
        if self.last_saved is None or self.dirty:
            folder = Path(self.output_dir) if self.output_dir else self.source.parent
            folder.mkdir(parents=True, exist_ok=True)
            with BytesIO() as buffer:
                self.book.save(buffer)
                for index in range(1, 10001):
                    dest = folder / f"{self.source.stem}.converted-{index}.xlsx"
                    try:
                        stream = dest.open("xb")
                    except FileExistsError:
                        continue
                    with stream:
                        stream.write(buffer.getbuffer())
                    self.last_saved = dest
                    self.dirty = False
                    break
                else:
                    raise FileExistsError("No free output name")
        if close:
            self.close()
        return self.last_saved

    def close(self):
        if self.book is not None:
            self.book.close()
            self.book = None


def finish(workbook, save):
    if save:
        return workbook.save(close=True)
    workbook.close()
