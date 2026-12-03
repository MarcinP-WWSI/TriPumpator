import sys
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget


class ToolPalette(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Tool)
        self.setWindowTitle("Tools")
        self.resize(200, 120)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Floating Tool Palette"))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Main Window")
        self.resize(500, 350)

        self.palette = ToolPalette(self)

        btn = QPushButton("Toggle Tool Window", self)
        btn.clicked.connect(self.toggle_palette)
        self.setCentralWidget(btn)

    def toggle_palette(self):
        if self.palette.isVisible():
            self.palette.hide()
        else:
            self.palette.show()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())