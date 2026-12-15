import csv


def total(path):
    with open(path, newline="") as fh:
        return sum(float(row[1]) for row in csv.reader(fh))


if __name__ == "__main__":
    print(total("sales.csv"))
