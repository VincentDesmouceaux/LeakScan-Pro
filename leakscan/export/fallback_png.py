import matplotlib.pyplot as plt
import requests

DATA_URL = "http://127.0.0.1:6500/connections.json"


def render_png(out="network.png"):
    data = requests.get(DATA_URL, timeout=10).json()

    xs, ys, cs = [], [], []
    for i, f in enumerate(data["features"]):
        xs.append(i)
        ys.append(f["properties"].get("score", 1))
        cs.append(f["properties"].get("score", 1))

    plt.figure(figsize=(10, 6))
    plt.scatter(xs, ys, c=cs, cmap="viridis")
    plt.title("LeakScan Network (CPU)")
    plt.savefig(out)
    print(f"[OK] Saved {out}")


if __name__ == "__main__":
    render_png()
