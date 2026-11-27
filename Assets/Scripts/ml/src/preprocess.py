import pickle
from pathlib import Path
import pandas as pd
from sklearn.preprocessing import MinMaxScaler

# Paths
ML_DIR = Path(__file__).resolve().parent.parent # Assets/Scripts/ml
PATH_DB = ML_DIR.parent / "raspi5" / "data" # Assets/Scripts/raspi5/data
PROCESSED_DIR = ML_DIR / "processed" # output folder for the pickle

# Split config
# Each numbered CSV is one person. This person goes to the test set; everyone
# else is used for training (one round of Leave-One-Subject-Out)
TEST_COLETA = "006"

def load_dataset(path_db: Path) -> pd.DataFrame:
    """Read every numbered CSV (001.csv, 002.csv, ...) into a single DataFrame."""
    db_list = []

    for i in range(1, 30):
        csv_path = path_db / f"{i:03d}.csv" # 001.csv, 002.csv, ..., 029.csv
        if csv_path.exists():
            df = pd.read_csv(csv_path)
            df["coleta"] = csv_path.stem # remember which person each row came from
            db_list.append(df)

    if not db_list:
        raise FileNotFoundError(f"No CSV files found in {path_db}")

    # ignore_index=True builds a fresh 0..N-1 index instead of repeating each file's index
    return pd.concat(db_list, ignore_index=True)


if __name__ == "__main__":
    db = load_dataset(PATH_DB)

    # Quick inspection
    print(db.shape)
    print(db.head())
    print(db.describe())
    print(db["coleta"].value_counts().sort_index()) # rows per person
    print(db["label"].value_counts()) # rows per class

    # Check for missing values
    print(db.isnull().sum())

    # Features and target
    # Features: the 42 landmark coordinates (21 points, X and Y)
    feature_cols = [c for c in db.columns if c.endswith(("_x", "_y"))]
    target_col = "label"

    # Train/test split by person
    train_db = db[db["coleta"] != TEST_COLETA] # everyone except the test person
    test_db = db[db["coleta"] == TEST_COLETA] # only the test person

    if test_db.empty:
        raise ValueError(f"Test person {TEST_COLETA} not found in the data")

    x_train = train_db[feature_cols].values
    y_train = train_db[target_col].values
    x_test = test_db[feature_cols].values
    y_test = test_db[target_col].values

    print("train persons:", sorted(train_db["coleta"].unique()))
    print("test persons: ", sorted(test_db["coleta"].unique()))

    # Normalizing the data
    scaler = MinMaxScaler()
    x_train = scaler.fit_transform(x_train)
    x_test = scaler.transform(x_test)

    print("train:", x_train.shape, y_train.shape)
    print("test: ", x_test.shape, y_test.shape)
    print(x_train[0])

    # Save
    PROCESSED_DIR.mkdir(exist_ok=True)
    output_path = PROCESSED_DIR / "dataset.pkl"

    with open(output_path, mode="wb") as f:
        pickle.dump(
            {
                "x_train": x_train,
                "y_train": y_train,
                "x_test": x_test,
                "y_test": y_test,
                "scaler": scaler,
                "feature_cols": feature_cols,
            },
            f,
        )

    print(f"Saved to {output_path}")