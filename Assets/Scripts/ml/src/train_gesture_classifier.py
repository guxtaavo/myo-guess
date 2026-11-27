import pickle
import time
from pathlib import Path
import joblib
import matplotlib.pyplot as plt
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.naive_bayes import GaussianNB
from sklearn.neighbors import KNeighborsClassifier
from sklearn.neural_network import MLPClassifier
from sklearn.svm import SVC
from sklearn.tree import DecisionTreeClassifier
from sklearn.metrics import (
    ConfusionMatrixDisplay,
    accuracy_score,
    classification_report,
    f1_score,
)

# Paths
ML_DIR = Path(__file__).resolve().parent.parent # Assets/Scripts/ml
PROCESSED_DIR = ML_DIR / "processed" # where preprocess.py saved dataset.pkl
MODELS_DIR = ML_DIR / "models" # output folder for the trained model

RANDOM_STATE = 42 # fixed seed so results are the same on every run

# Models to compare (to add or remove one, just edit this list)
MODELS = {
    "Logistic Regression": LogisticRegression(max_iter=1000),
    "KNN": KNeighborsClassifier(n_neighbors=5),
    "SVM": SVC(random_state=RANDOM_STATE),
    "Decision Tree": DecisionTreeClassifier(random_state=RANDOM_STATE),
    "Random Forest": RandomForestClassifier(random_state=RANDOM_STATE),
    "Gradient Boosting": HistGradientBoostingClassifier(random_state=RANDOM_STATE),
    "Naive Bayes": GaussianNB(),
    "MLP (neural net)": MLPClassifier(max_iter=500, random_state=RANDOM_STATE),
}


def plot_confusion_matrix(y_true, y_pred, title, ax):
    """Draw one confusion matrix. Each row adds up to 100% (share of that real gesture)."""
    ConfusionMatrixDisplay.from_predictions(
        y_true,
        y_pred,
        normalize="true", # percentages per real gesture, easier to compare than raw counts
        values_format=".0%",
        cmap="Blues",
        colorbar=False,
        xticks_rotation=45,
        ax=ax,
    )
    ax.set_title(title)
    ax.set_xlabel("Predicted")
    ax.set_ylabel("Real")


if __name__ == "__main__":
    # Load the data saved by preprocess.py
    with open(PROCESSED_DIR / "dataset.pkl", "rb") as f:
        data = pickle.load(f) # it's a dict, so read each item by its key

    x_train = data["x_train"]
    y_train = data["y_train"]
    x_test = data["x_test"]
    y_test = data["y_test"]

    print("train:", x_train.shape, y_train.shape)
    print("test: ", x_test.shape, y_test.shape)
    print()

    # Train and evaluate each model
    results = []

    for name, model in MODELS.items():
        start = time.perf_counter()
        model.fit(x_train, y_train)
        fit_time = time.perf_counter() - start

        y_pred = model.predict(x_test)
        acc = accuracy_score(y_test, y_pred)
        f1 = f1_score(y_test, y_pred, average="macro") # every gesture weighs the same

        results.append((name, acc, f1, fit_time, y_pred))
        print(f"{name} done")

    # Ranking (best F1 first)
    results.sort(key=lambda r: r[2], reverse=True)

    print()
    print(f"{'Model':<20} {'Accuracy':>9} {'F1 macro':>9} {'Time (s)':>9}")
    for name, acc, f1, fit_time, _ in results:
        print(f"{name:<20} {acc:>9.3f} {f1:>9.3f} {fit_time:>9.2f}")

    # Details for the best model (how it did on each gesture)
    best_name, _, _, _, best_pred = results[0]
    best_model = MODELS[best_name]

    print(f"\nBest model: {best_name}")
    print(classification_report(y_test, best_pred))

    # Confusion matrices
    # All models side by side, in ranking order
    n_cols = 4
    n_rows = -(-len(results) // n_cols) # round up
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(5 * n_cols, 4.5 * n_rows))
    axes = axes.flatten()

    for ax, (name, _, f1, _, y_pred) in zip(axes, results):
        plot_confusion_matrix(y_test, y_pred, f"{name} (F1 = {f1:.3f})", ax)

    for ax in axes[len(results):]: # hide empty slots
        ax.axis("off")

    fig.tight_layout()

    # Save the best model together with the scaler
    # (new data must be normalized the same way before predicting)
    MODELS_DIR.mkdir(exist_ok=True)
    output_path = MODELS_DIR / "gesture_classifier.joblib"

    joblib.dump(
        {
            "model": best_model,
            "model_name": best_name,
            "scaler": data["scaler"],
            "feature_cols": data["feature_cols"],
        },
        output_path,
    )

    print(f"Saved to {output_path}")

    # Show the plots (the script ends when you close the windows)
    plt.show()