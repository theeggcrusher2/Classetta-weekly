"""Find dialog: nested groups of criteria (AND/OR/XOR), saved filters."""

from typing import List

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..model.catalog import CatalogDocument, Node
from ..model.search import (
    AVAILABLE_FIELDS,
    UNAVAILABLE_FIELDS,
    And,
    Criterion,
    Or,
    Xor,
    expression_from_dict,
    expression_to_dict,
    scope_nodes,
    search,
)
from ..prefs import Preferences

OPS = ("contains", "equals", "starts_with", "ends_with", "pcre",
       "gt", "lt", "gte", "lte")
SCOPES = (
    ("all", "All disks"),
    ("hierarchy", "Current hierarchy"),
    ("inside_selection", "Inside selection"),
    ("selection_only", "Selection only"),
)
COMBINERS = (("AND", And), ("OR", Or), ("XOR", Xor))


class _Row(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.field = QComboBox(self)
        self.field.addItems(sorted(AVAILABLE_FIELDS | UNAVAILABLE_FIELDS))
        self.op = QComboBox(self)
        self.op.addItems(OPS)
        self.value = QLineEdit(self)
        self.value.setPlaceholderText("Text, or a PCRE pattern with op pcre")
        self.case = QCheckBox("Match case", self)
        layout = QHBoxLayout(self)
        layout.addWidget(self.field)
        layout.addWidget(self.op)
        layout.addWidget(self.value, 1)
        layout.addWidget(self.case)
        layout.setContentsMargins(0, 0, 0, 0)

    def criterion(self) -> Criterion:
        return Criterion(self.field.currentText(), self.op.currentText(),
                         self.value.text(), self.case.isChecked())

    def load(self, expr: Criterion) -> None:
        self.field.setCurrentText(expr.field)
        self.op.setCurrentText(expr.op)
        self.value.setText(str(expr.value))
        self.case.setChecked(expr.case_sensitive)


class _Group(QWidget):
    """A named combiner with criteria and nested groups as its terms."""

    def __init__(self, root: bool = False, parent=None):
        super().__init__(parent)
        self._root = root
        self._rows: List[_Row] = []
        self._groups: List[_Group] = []

        self.combine = QComboBox(self)
        self.combine.addItems([name for name, _ in COMBINERS])
        header = QHBoxLayout()
        header.addWidget(QLabel("Match"))
        header.addWidget(self.combine)
        header.addStretch(1)

        self.rows_layout = QVBoxLayout()
        self.groups_layout = QVBoxLayout()
        actions = QHBoxLayout()
        self._add_row = QPushButton("Add criterion", self)
        self._add_group = QPushButton("Add group", self)
        self._remove = QPushButton("Remove group", self)
        self._add_row.clicked.connect(self.add_row)
        self._add_group.clicked.connect(self.add_group)
        actions.addWidget(self._add_row)
        actions.addWidget(self._add_group)
        if not root:
            actions.addWidget(self._remove)
            self._remove.clicked.connect(self._delete)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addLayout(self.rows_layout)
        layout.addLayout(self.groups_layout)
        layout.addLayout(actions)
        layout.setContentsMargins(4, 4, 4, 4)

    def add_row(self) -> None:
        row = _Row(self)
        self._rows.append(row)
        self.rows_layout.addWidget(row)

    def add_group(self) -> None:
        group = _Group(parent=self)
        self._groups.append(group)
        self.groups_layout.addWidget(group)
        group._remove.clicked.connect(lambda: self.remove_group(group))

    def remove_group(self, group: "_Group") -> None:
        if group in self._groups:
            self._groups.remove(group)
            self.groups_layout.removeWidget(group)
            group.deleteLater()

    def _delete(self) -> None:
        self.setParent(None)
        self.deleteLater()

    def expression(self):
        terms = [row.criterion() for row in self._rows]
        terms += [group.expression() for group in self._groups]
        cls = dict(COMBINERS)[self.combine.currentText()]
        return cls(terms)

    def load(self, data: dict) -> None:
        for group in list(self._groups):
            self.remove_group(group)
        for row in list(self._rows):
            self.rows_layout.removeWidget(row)
            row.deleteLater()
        self._rows.clear()
        self.combine.setCurrentText(data.get("type", "and").upper())
        for term in data.get("terms", []):
            if term.get("type") == "criterion":
                self.add_row().load(Criterion(
                    term.get("field", "name"), term.get("op", "contains"),
                    term.get("value", ""), bool(term.get("case_sensitive"))))
            else:
                self.add_group().load(term)


class FindDialog(QDialog):
    node_selected = pyqtSignal(object)

    def __init__(self, document: CatalogDocument, selected: List[Node],
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Find")
        self.document = document
        self.selected = selected
        self.results: List[Node] = []
        self.prefs = Preferences.load()

        self._root = _Group(root=True, parent=self)
        self._rows = self._root._rows  # compatibility with simple callers
        self._root.add_row()

        self._scope = QComboBox(self)
        for key, label in SCOPES:
            self._scope.addItem(label, key)
        self._saved = QComboBox(self)
        self._saved.addItem("")
        self._saved.addItems(sorted(self.prefs.saved_filters))
        self._save_name = QLineEdit(self)
        self._save_name.setPlaceholderText("Filter name")

        self._list = QListWidget(self)
        self._list.itemDoubleClicked.connect(self._activate)
        self._message = QLabel(self)

        buttons = QDialogButtonBox(self)
        self._save = buttons.addButton("Save filter", QDialogButtonBox.ButtonRole.ActionRole)
        self._delete = buttons.addButton("Delete filter", QDialogButtonBox.ButtonRole.ActionRole)
        self._find = buttons.addButton("Find", QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        self._save.clicked.connect(self.save_filter)
        self._delete.clicked.connect(self.delete_filter)
        self._find.clicked.connect(self.run)
        self._saved.currentTextChanged.connect(self._load_named)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Criteria"))
        layout.addWidget(self._root)
        layout.addWidget(QLabel("Search in"))
        layout.addWidget(self._scope)
        filter_layout = QHBoxLayout()
        filter_layout.addWidget(QLabel("Saved filter"))
        filter_layout.addWidget(self._saved, 1)
        filter_layout.addWidget(self._save_name)
        layout.addLayout(filter_layout)
        layout.addWidget(buttons)
        layout.addWidget(self._message)
        layout.addWidget(self._list, 1)

    def _load_named(self, name: str) -> None:
        if not name:
            return
        try:
            self._root.load(self.prefs.saved_filters[name])
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Find", f"Cannot load filter: {exc}")

    def save_filter(self) -> None:
        name = self._save_name.text().strip()
        if not name:
            name, ok = QInputDialog.getText(self, "Save filter", "Name:")
            if not ok or not name.strip():
                return
            name = name.strip()
        self.prefs.saved_filters[name] = expression_to_dict(self._root.expression())
        self.prefs.save()
        if self._saved.findText(name) < 0:
            self._saved.addItem(name)
        self._saved.setCurrentText(name)
        self._message.setText(f"Saved filter {name}")

    def delete_filter(self) -> None:
        name = self._saved.currentText()
        if not name:
            return
        self.prefs.saved_filters.pop(name, None)
        self.prefs.save()
        self._saved.removeItem(self._saved.findText(name))
        self._message.setText(f"Deleted filter {name}")

    def run(self) -> None:
        expression = self._root.expression()
        scope = self._scope.currentData()
        self.results, unavailable = search(
            self.document, expression, mode=scope, selected=self.selected)
        self._list.clear()
        for node in self.results:
            self._list.addItem(node.label)
        if unavailable:
            names = ", ".join(sorted(unavailable))
            self._message.setText(f"Not stored in this catalog: {names}")
        else:
            self._message.setText(f"{len(self.results)} match(es)")

    def _activate(self, item) -> None:
        index = self._list.row(item)
        if 0 <= index < len(self.results):
            self.node_selected.emit(self.results[index])
