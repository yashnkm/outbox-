import random
import time


def pause(range_sec) -> None:
    """Sleep a random time within [low, high] seconds."""
    low, high = range_sec
    time.sleep(random.uniform(low, high))
