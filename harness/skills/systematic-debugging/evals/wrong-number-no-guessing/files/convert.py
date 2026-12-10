lines = open("prices.txt").read().split()
total = 0.0
for i in range(len(lines) - 1):
    total += float(lines[i])
print(f"{total:.2f}")
