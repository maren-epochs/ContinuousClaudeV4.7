import json

with open("config.json", encoding="utf-8") as fh:
    cfg = json.load(fh)


def final_price(base):
    discounted = base * (1 - cfg["discount"])
    return round(discounted * (1 + cfg["tax"]), 2)


if __name__ == "__main__":
    print(f"{final_price(100.0):.2f}")
