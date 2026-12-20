from deployment.demo_data import prepare

def test_sample_demo(tmp_path):
    engine = prepare(tmp_path / "sample.sqlite")
    assert len(engine.documents) == 2
    result = engine.answer("How does supervised learning work?")
    assert result["sources"]
    assert "machine-learning-basics.txt" in result["answer"]
    text = engine.documents["machine-learning-basics.txt"]["text"]
    assert engine.summarize(text)
    assert engine.generate_quiz(text)
