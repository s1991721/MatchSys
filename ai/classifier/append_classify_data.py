import csv
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
SOURCE_PATH = BASE_DIR / "data" / "wrong_mails_20261209202146.csv"
TARGET_PATH = BASE_DIR / "data" / "data_classify_v2.csv"

FIELD_MAP = {
    "id": "id",
    "Subject": "title",
    "Body": "body",
    "label": "correct_label",
}


def main():
    with SOURCE_PATH.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not set(FIELD_MAP.values()).issubset(reader.fieldnames or []):
            raise ValueError("源文件缺少所需列")
        rows = [
            {target: row[source] for target, source in FIELD_MAP.items()}
            for row in reader
        ]

    with TARGET_PATH.open("r", encoding="utf-8-sig", newline="") as file:
        headers = next(csv.reader(file))
    if not set(FIELD_MAP).issubset(headers):
        raise ValueError("目标文件缺少所需列")
    # 确保原文件最后一行没有换行时，新记录仍从下一行开始。
    with TARGET_PATH.open("rb+") as file:
        file.seek(-1, 2)
        if file.read(1) not in (b"\n", b"\r"):
            file.write(b"\n")
    with TARGET_PATH.open("a", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        writer.writerows(rows)

    print(f"已向 {TARGET_PATH} 追加 {len(rows)} 条数据")


if __name__ == "__main__":
    main()
