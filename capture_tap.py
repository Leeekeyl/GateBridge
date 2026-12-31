# -*- coding: utf-8 -*-
"""
Делает скриншот экрана эмулятора через ADB, показывает его в окне.
Кликни мышкой по кнопке открытия ворот прямо на скриншоте —
скрипт выдаст X_TAP и Y_TAP для полей x_tap и y_tap в config.json.

Зависимости: только стандартная библиотека Python (tkinter встроен).
"""

import subprocess
import sys
import os
import tkinter as tk
from tkinter import messagebox

ADB_PATH = os.environ.get("ADB_PATH", "adb.exe")
DEVICE_ADDRESS = "emulator-5554"
SCREENSHOT_PATH = os.path.join(os.path.dirname(__file__), "screen_tmp.png")

# Максимальный размер окна предпросмотра (скриншот масштабируется под экран)
MAX_W = 1200
MAX_H = 800


def adb(*args):
    return subprocess.run(
        [ADB_PATH, "-s", DEVICE_ADDRESS, *args],
        capture_output=True,
    )


def take_screenshot():
    print("Делаю скриншот экрана эмулятора...")
    subprocess.run([ADB_PATH, "connect", DEVICE_ADDRESS], capture_output=True)

    result = subprocess.run(
        [ADB_PATH, "-s", DEVICE_ADDRESS, "exec-out", "screencap", "-p"],
        capture_output=True,
    )

    if result.returncode != 0 or len(result.stdout) < 1000:
        print("Ошибка при снятии скриншота.")
        print("stderr:", result.stderr.decode(errors="replace"))
        sys.exit(1)

    with open(SCREENSHOT_PATH, "wb") as f:
        f.write(result.stdout)

    print(f"Скриншот сохранён: {SCREENSHOT_PATH}")
    return SCREENSHOT_PATH


def show_and_pick(screenshot_path):
    root = tk.Tk()
    root.title("Кликни по кнопке открытия ворот — получишь координаты")

    img = tk.PhotoImage(file=screenshot_path)
    orig_w = img.width()
    orig_h = img.height()

    # Масштабируем вниз если картинка большая
    scale = min(MAX_W / orig_w, MAX_H / orig_h, 1.0)
    disp_w = int(orig_w * scale)
    disp_h = int(orig_h * scale)

    if scale < 1.0:
        # tkinter PhotoImage умеет только integer subsample/zoom
        # Округляем subsample до ближайшего целого
        sub = max(1, round(1 / scale))
        img = img.subsample(sub, sub)
        disp_w = img.width()
        disp_h = img.height()
        actual_scale = 1 / sub
    else:
        actual_scale = 1.0

    canvas = tk.Canvas(root, width=disp_w, height=disp_h, cursor="crosshair")
    canvas.pack()
    canvas.create_image(0, 0, anchor="nw", image=img)

    label = tk.Label(root, text="Кликни ОДИН РАЗ по кнопке ворот на картинке",
                     font=("Arial", 12), fg="red")
    label.pack(pady=4)

    result = {}

    def on_click(event):
        tap_x = round(event.x / actual_scale)
        tap_y = round(event.y / actual_scale)
        result["x"] = tap_x
        result["y"] = tap_y

        print(f"\n>>> Тап зафиксирован: X_TAP = {tap_x}   Y_TAP = {tap_y}")
        print("Впиши эти числа в config.json (поля x_tap и y_tap).")

        label.config(text=f"X_TAP = {tap_x}   Y_TAP = {tap_y}  — запомни эти числа, закрой окно",
                     fg="green")
        # Рисуем крестик на месте клика
        r = 8
        canvas.create_line(event.x - r, event.y, event.x + r, event.y, fill="red", width=2)
        canvas.create_line(event.x, event.y - r, event.x, event.y + r, fill="red", width=2)

    canvas.bind("<Button-1>", on_click)
    root.mainloop()

    return result.get("x"), result.get("y")


def main():
    screenshot_path = take_screenshot()
    tap_x, tap_y = show_and_pick(screenshot_path)

    if tap_x is not None:
        print(f"\nИтого: X_TAP = {tap_x}, Y_TAP = {tap_y}")
    else:
        print("Клик не был зафиксирован.")

    # Удаляем временный скриншот
    try:
        os.remove(screenshot_path)
    except OSError:
        pass


if __name__ == "__main__":
    main()
