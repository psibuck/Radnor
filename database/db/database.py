import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

# Keep the database in the project root, whatever folder the app is started from.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATABASE_URL = (
    "sqlite:///" + os.path.join(PROJECT_ROOT, "app.db").replace("\\", "/")
    # Can later be: "postgresql://user:pass@localhost/dbname"
)

engine = create_engine(DATABASE_URL, echo=True)

SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()
