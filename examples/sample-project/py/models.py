from dataclasses import dataclass
from enum import Enum

class Role(Enum):
    ADMIN = 1
    USER = 2

@dataclass
class User:
    id: int
    name: str
    role: Role

class Database:
    def __init__(self, path: str):
        self.path = path
        self.users: list[User] = []
        self.cache = Cache()

    def add(self, user: User) -> None:
        self.users.append(user)
        self.cache.invalidate()

    def find(self, uid: int) -> User | None:
        hit = self.cache.get(uid)
        return hit or next((u for u in self.users if u.id == uid), None)

class Cache:
    def __init__(self):
        self.data = {}
    def get(self, k):
        return self.data.get(k)
    def invalidate(self):
        self.data.clear()
