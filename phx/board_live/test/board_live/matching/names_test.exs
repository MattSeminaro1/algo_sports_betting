defmodule BoardLive.NamesTest do
  @moduledoc """
  Same fixed assertions as shared/names.py's own `if __name__ == "__main__"`
  self-test block -- a straight port should pass the exact cases the
  original author already picked as the ones that matter.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Names

  test "normalize_name matches the Python self-tests exactly" do
    assert Names.normalize_name("Ronald Acuña Jr.") == "ronald acuna"
    assert Names.normalize_name("A.J. Puk") == "aj puk"
  end

  test "name_key drops middle tokens, keeping first and last" do
    assert Names.name_key("Michael A. Taylor") == "michael taylor"
    assert Names.name_key("Ronald Acuña Jr.") == "ronald acuna"
  end

  test "name_key is stable for a plain two-token name" do
    assert Names.name_key("Aaron Judge") == "aaron judge"
  end

  test "similarity is 1.0 for identical names" do
    assert Names.similarity("Shohei Ohtani", "Shohei Ohtani") == 1.0
    assert Names.similarity("Aaron Judge", "Aaron Judge") == 1.0
  end

  test "accent+suffix differences normalize away entirely (score is 1.0, not just high)" do
    # "Ronald Acuña Jr." and "Ronald Acuna" normalize to the identical string
    # once accents and the suffix are stripped -- this is the na == nb fast
    # path, not fuzzy matching, and the score should say so exactly.
    assert Names.similarity("Ronald Acuna", "Ronald Acuña Jr.") == 1.0
  end

  test "a genuine spelling difference scores high but strictly below 1.0" do
    score = Names.similarity("Aaron Judge", "Aron Judge")
    assert score > 0.8 and score < 1.0
  end

  test "best_match finds an exact name_key hit even with accents/suffix differences" do
    candidates = %{"Ronald Acuña Jr." => 1, "Aaron Judge" => 2}
    assert {"Ronald Acuña Jr.", 1, 1.0} = Names.best_match("Ronald Acuna", candidates)
  end

  test "best_match returns nil below the similarity threshold" do
    candidates = %{"Aaron Judge" => 1, "Shohei Ohtani" => 2}
    assert Names.best_match("Totally Different Person", candidates) == nil
  end

  test "empty and nil names normalize to empty rather than raising" do
    assert Names.normalize_name(nil) == ""
    assert Names.normalize_name("") == ""
    assert Names.name_key(nil) == ""
  end
end
