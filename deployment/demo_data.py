from dataclasses import dataclass
from core.engine import IKRLSApp

@dataclass
class Sample:
    name: str
    text: str
    def getvalue(self):
        return self.text.encode("utf-8")

SAMPLES = [
    Sample("machine-learning-basics.txt", "Supervised learning trains a model using examples paired with target labels. Classification predicts categories, and regression predicts numeric values. A validation dataset estimates performance on examples that were not used to fit the model. Overfitting occurs when a model captures training-specific patterns that fail to generalize. Cross-validation divides available examples into folds to evaluate generalization across multiple splits."),
    Sample("information-retrieval-basics.txt", "Information retrieval finds documents or passages relevant to a query. Term frequency measures how often a word appears in a document. Inverse document frequency reduces the weight of common words across a collection. TF-IDF combines these measures to represent documents as vectors. Cosine similarity compares the direction of vectors. Retrieved passages provide supporting evidence for an explanation, but relevant evidence does not guarantee that an answer is correct.")
]
def prepare(db_path):
    engine = IKRLSApp(db_path=db_path)
    results = engine.ingest_files(SAMPLES)
    if len(results) != 2 or any(result["status"] != "ok" for result in results):
        raise RuntimeError("Sample ingestion failed")
    return engine
