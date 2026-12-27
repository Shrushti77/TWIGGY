import json
import pathlib
import sys

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.db import Base, SessionLocal, engine
from app.models import Dish, Restaurant

DATA=pathlib.Path(__file__).resolve().parents[1]/"data"
def main():
    Base.metadata.create_all(engine)
    db=SessionLocal()
    try:
        if db.query(Restaurant).count() and db.query(Dish).count():
            print("Dataset already seeded; use --force to replace.")
            if "--force" not in sys.argv:return
            db.query(Dish).delete();db.query(Restaurant).delete();db.commit()
        restaurants=json.loads((DATA/"restaurants.json").read_text())
        dishes=json.loads((DATA/"dishes.json").read_text())
        db.add_all([Restaurant(**r) for r in restaurants]);db.commit()
        db.add_all([Dish(**d) for d in dishes]);db.commit()
        print(f"Seeded {len(restaurants)} restaurants and {len(dishes)} dishes.")
    finally:db.close()
if __name__=="__main__":main()
