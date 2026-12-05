from datetime import date

from florhako.config import load_settings
from florhako.doctor import Report, check_files, main
from florhako.stock import validate_csv

TODAY = date(2026, 12, 5)
HEADER = "id,name,name_en,category,color,qty,price,stem_cm,received,shelf_life_days\n"


def write(tmp_path, body, name="stock.csv"):
    p = tmp_path / name
    p.write_text(HEADER + body, encoding="utf-8")
    return p


def test_example_stock_is_valid():
    from florhako.config import PROJECT_ROOT
    items, issues = validate_csv(PROJECT_ROOT / "data" / "stock.example.csv", TODAY)
    assert len(items) == 6 and not [i for i in issues if i.fatal]


def test_validate_reports_rows(tmp_path):
    p = write(tmp_path, "a,Роза,rose,flower,красный,10,250,50,2026-12-04,7\n"
                        "a,Роза,rose,flower,красный,10,250,50,2026-12-04,7\n"
                        "b,Кактус,cactus,cactus,зелёный,1,100,10,2026-12-04,30\n"
                        "c,Пион,,flower,розовый,ten,890,50,2026-12-04,5\n"
                        "d,Лилия,,flower,белый,5,590,70,2026-12-09,7\n")
    items, issues = validate_csv(p, TODAY)
    def at(row):
        return " | ".join(i.message for i in issues if i.row == row)
    assert "повторяется" in at(3)
    assert "категория" in at(4)
    assert any(i.fatal for i in issues if i.row == 5)
    assert "в будущем" in at(6) and "name_en" in at(6)
    assert [i.id for i in items] == ["a", "d"]
    assert any(not i.fatal and "зелени" in i.message for i in issues)


def test_missing_columns_and_encoding(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text("id,name\nx,y\n", encoding="utf-8")
    assert "Нет колонок" in validate_csv(p, TODAY)[1][0].message
    p.write_bytes(HEADER.encode() + "a,Роза,rose,flower,красный,10,250,50,2026-12-04,7\n".encode("cp1251"))
    assert "UTF-8" in validate_csv(p, TODAY)[1][0].message
    assert "не найден" in validate_csv(tmp_path / "nope.csv", TODAY)[1][0].message


def test_new_shop_env_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SHOP_NAME", "Чужой магазин")  # переменная окружения не должна перебить файл
    stock = write(tmp_path, "a,Роза,rose,flower,красный,10,250,50,2026-12-04,7\n")
    env = tmp_path / "roza.env"
    env.write_text(f'SHOP_NAME="Роза ветров"\nSTOCK_FILE={stock}\nTELEGRAM_BOT_TOKEN=t\n'
                   f"LLM_API_KEY=k\nLLM_MODEL=m\nFLORIST_CHAT_ID=1\n", encoding="utf-8")
    s = load_settings(env)
    assert s.shop_name == "Роза ветров" and s.stock_file == stock
    report = Report()
    check_files(s, TODAY, report)
    assert report.errors == 0
    assert any("mock" in line for line in report.lines)
    assert main(["--env", str(env)]) == 0
    assert "Готово к запуску" in capsys.readouterr().out


def test_doctor_fails_on_empty_env(tmp_path, monkeypatch):
    for name in ("TELEGRAM_BOT_TOKEN", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / "empty.env"
    env.write_text(f"STOCK_FILE={tmp_path / 'none.csv'}\n", encoding="utf-8")
    assert main(["--env", str(env)]) == 1
    assert main(["--env", str(tmp_path / "missing.env")]) == 1
