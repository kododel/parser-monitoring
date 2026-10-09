"""Демо-стенд: два прогона парсера по локальному каталогу с изменением цен.

Зачем нужен. Основной демо-сайт (books.toscrape.com) отдаёт одни и те же
цены, поэтому на нём не видно главного: определения изменений, истории
замеров, графика динамики и уведомления. Здесь поднимается локальный каталог,
цены в нём меняются между прогонами, и парсер показывает реальную работу.

Стенд не ходит в интернет и не трогает рабочую базу: у него свои временные
файлы, свой sites.json и свой Excel в demo/out/.

Запуск:
    python scripts/demo_run.py

После прогона: demo/out/ceny_*.xlsx – открыть и посмотреть листы.
"""

from __future__ import annotations

import shutil
import socket
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Скрипт лежит в scripts/, а пакет parser – в корне проекта. При запуске
# файлом корень в sys.path не попадает, поэтому добавляем его руками:
# команда из README должна работать как есть, без PYTHONPATH.
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from parser.config import DEFAULT_USER_AGENT, Selectors, Settings, SiteConfig  # noqa: E402
from parser.fetcher import Fetcher  # noqa: E402
from parser.monitor import run_once  # noqa: E402
from parser.report import export_to_excel  # noqa: E402
from parser.storage import Storage  # noqa: E402

OUT_DIR = BASE_DIR / "demo" / "out"

# Товары демо-магазина: вторая цена – то, что стало после "переоценки".
# Так у парсера появляется настоящее изменение, а не нарисованное.
PRODUCTS = [
    ("Кроссовки Nike Air", "7 490 ₽", "6 590 ₽", "в наличии", "Four"),
    ("Рюкзак городской 25 л", "2 190 ₽", "2 190 ₽", "в наличии", "Three"),
    ("Термокружка 500 мл", "1 490 ₽", "1 290 ₽", "в наличии", "Five"),
    ("Коврик для йоги", "1 990 ₽", "2 290 ₽", "в наличии", "Three"),
    ("Бутылка для воды 0,7 л", "890 ₽", "890 ₽", "в наличии", "Four"),
    ("Скакалка скоростная", "690 ₽", "590 ₽", "в наличии", "Three"),
    ("Гантели 2x5 кг", "3 490 ₽", "3 190 ₽", "в наличии", "Five"),
    ("Эспандер набор", "1 190 ₽", "1 190 ₽", "нет в наличии", "Two"),
    ("Массажный ролик", "2 890 ₽", "2 590 ₽", "в наличии", "Four"),
    ("Спортивные носки, 3 пары", "590 ₽", "650 ₽", "в наличии", "Three"),
]

PAGE = """<!DOCTYPE html>
<html lang="ru">
<head><meta charset="utf-8"><title>{title}</title></head>
<body>
<h1>{title}</h1>
<div class="catalog">
{items}
</div>
{next_link}
</body>
</html>
"""

ITEM = """  <article class="product">
    <h3><a href="product-{index}.html" title="{name}">{name}</a></h3>
    <p class="star-rating {rating}"></p>
    <span class="price">{price}</span>
    <span class="stock">{stock}</span>
  </article>
"""


def render_pages(directory: Path, price_key: int) -> None:
    """Раскладывает каталог в двух страницах, чтобы работала пагинация."""
    half = (len(PRODUCTS) + 1) // 2
    chunks = [PRODUCTS[:half], PRODUCTS[half:]]
    for number, chunk in enumerate(chunks, start=1):
        items = "\n".join(
            ITEM.format(
                index=PRODUCTS.index(product) + 1,
                name=product[0],
                price=product[price_key],
                stock=product[3],
                rating=product[4],
            )
            for product in chunk
        )
        next_link = (
            f'<a class="next" href="page-{number + 1}.html">Следующая</a>'
            if number < len(chunks)
            else ""
        )
        (directory / f"page-{number}.html").write_text(
            PAGE.format(title="Демо-магазин: спорт и отдых", items=items, next_link=next_link),
            encoding="utf-8",
        )


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 – глушим лог сервера
        pass


def serve(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    port = free_port()
    handler = partial(QuietHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def demo_settings(work_dir: Path, directory: Path, port: int) -> tuple[Settings, SiteConfig]:
    db_path = work_dir / "demo.db"
    export_dir = OUT_DIR
    export_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        db_path=db_path,
        export_dir=export_dir,
        sites_file=directory / "sites.json",
        user_agent=DEFAULT_USER_AGENT,
        timeout=5,
    )
    config = SiteConfig(
        key="demo",
        title="Демо-магазин: спорт и отдых",
        base_url=f"http://127.0.0.1:{port}/",
        start_url=f"http://127.0.0.1:{port}/page-1.html",
        selectors=Selectors(
            item="article.product",
            link="h3 a",
            price="span.price",
            title_attr="title",
            availability="span.stock",
            next_page="a.next",
        ),
        max_pages=3,
        request_delay=0.0,
        respect_robots=True,
        in_stock_text="в наличии",
    )
    return settings, config


def run_pass(storage: Storage, config: SiteConfig, settings: Settings, label: str):
    print(f"\n=== Прогон: {label} ===")
    with Fetcher(
        user_agent=settings.user_agent,
        delay=config.request_delay,
        timeout=settings.timeout,
        respect_robots=config.respect_robots,
    ) as fetcher:
        result = run_once(config, storage, fetcher)

    print(f"  собрано товаров: {result.collected}")
    if result.new_products:
        print(f"  новых: {result.new_products}")
    if result.changes:
        print(f"  изменения цен ({len(result.changes)}):")
        for change in result.changes:
            print(
                f"    {change.arrow} {change.product.short_title}: "
                f"{change.old_price:g} -> {change.new_price:g} ({change.percent:+.1f}%)"
            )
    else:
        print("  цены не изменились")
    return result


def main() -> int:
    work_dir = Path(tempfile.mkdtemp(prefix="parser-demo-"))
    directory = work_dir / "site"
    directory.mkdir()
    (directory / "sites.json").write_text("{}", encoding="utf-8")
    (directory / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")

    render_pages(directory, price_key=1)
    server, port = serve(directory)
    settings, config = demo_settings(work_dir, directory, port)

    try:
        with Storage(settings.db_path) as storage:
            run_pass(storage, config, settings, "первый сбор, цены как есть")

            # Замер пишется с точностью до секунды. Два прогона внутри одной
            # секунды склеятся в одну точку, и график динамики не построится.
            # В реальной работе прогоны разнесены по расписанию, здесь пауза.
            time.sleep(1.2)

            render_pages(directory, price_key=2)
            run_pass(storage, config, settings, "второй сбор после переоценки")

            stats = storage.stats()
            path = export_to_excel(storage, settings.export_dir)

        print("\n=== Итог ===")
        print(f"  товаров отслеживается:  {stats['products']}")
        print(f"  всего замеров цены:     {stats['measurements']}")
        print(f"  изменений за всё время: {stats['changes']}")
        print(f"\nExcel готов: {path}")
        print("Открыть его и посмотреть: листы Товары, Изменения, История, Динамика.")
    finally:
        server.shutdown()
        shutil.rmtree(work_dir, ignore_errors=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
