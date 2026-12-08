from models import Database, User, Role

def load_config(path: str) -> dict:
    return parse_lines(open(path).read())

def parse_lines(text):
    return {k: v for k, v in (l.split("=") for l in text.splitlines())}

def unused_helper():
    pass

def main():
    cfg = load_config("app.cfg")
    db = Database(cfg["db"])
    db.add(User(1, "ann", Role.ADMIN))
    print(db.find(1))

if __name__ == "__main__":
    main()
