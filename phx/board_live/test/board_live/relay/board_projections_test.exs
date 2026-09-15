defmodule BoardLive.Relay.BoardProjectionsTest do
  @moduledoc """
  Tests against small fixture JSON:API documents shaped like a real
  /projections response, mirroring prediction/pickem_bridge.py's own
  `_projection_rows` tests-by-construction (there isn't a dedicated
  Python test file for it either -- this is the first).
  """
  use ExUnit.Case, async: true

  alias BoardLive.Relay.BoardProjections

  defp doc(projection_overrides \\ %{}, included \\ nil) do
    %{
      "data" => [
        Map.merge(
          %{
            "id" => "p1",
            "attributes" => %{
              "line_score" => 0.5,
              "stat_type" => "Home Runs",
              "odds_type" => "standard",
              "status" => "pre_game",
              "start_time" => "2026-09-14T23:00:00Z",
              "is_promo" => false
            },
            "relationships" => %{
              "new_player" => %{"data" => %{"type" => "new_player", "id" => "np1"}},
              "league" => %{"data" => %{"type" => "league", "id" => "lg1"}}
            }
          },
          projection_overrides
        )
      ],
      "included" =>
        included ||
          [
            %{
              "type" => "new_player",
              "id" => "np1",
              "attributes" => %{"display_name" => "Aaron Judge", "team" => "NYY"}
            },
            %{"type" => "league", "id" => "lg1", "attributes" => %{"name" => "MLB"}}
          ]
    }
  end

  test "resolves player and league through the included index" do
    [row] = BoardProjections.rows(doc())

    assert row["projection_id"] == "p1"
    assert row["player_display_name"] == "Aaron Judge"
    assert row["player_team"] == "NYY"
    assert row["league"] == "MLB"
    assert row["stat_type"] == "Home Runs"
    assert row["line_score"] === 0.5
    assert row["tier"] == "standard"
    assert row["is_promo"] == false
  end

  test "a row with no line_score is dropped, not crashed on" do
    d = doc(%{"attributes" => %{"stat_type" => "Home Runs"}})
    assert BoardProjections.rows(d) == []
  end

  test "an unresolvable relationship (missing from included) yields nils, not a crash" do
    d = doc(%{}, [])
    [row] = BoardProjections.rows(d)
    assert row["player_display_name"] == nil
    assert row["league"] == nil
  end

  test "tier falls back to \"standard\" when odds_type is absent" do
    d = doc(%{"attributes" => %{"line_score" => 0.5, "stat_type" => "Hits"}})
    [row] = BoardProjections.rows(d)
    assert row["tier"] == "standard"
  end

  test "league falls back to the attribute-level league fields when no league relationship resolves" do
    d =
      doc(
        %{
          "attributes" => %{
            "line_score" => 0.5,
            "stat_type" => "Hits",
            "league" => "NCAAF"
          },
          "relationships" => %{
            "new_player" => %{"data" => %{"type" => "new_player", "id" => "np1"}}
          }
        },
        [
          %{
            "type" => "new_player",
            "id" => "np1",
            "attributes" => %{"display_name" => "Aaron Judge"}
          }
        ]
      )

    [row] = BoardProjections.rows(d)
    assert row["league"] == "NCAAF"
  end

  test "an empty or malformed document yields no rows, not an error" do
    assert BoardProjections.rows(%{}) == []
    assert BoardProjections.rows(%{"data" => nil}) == []
    assert BoardProjections.rows("not a document") == []
  end

  test "line_score is always a float, even from an integer JSON value" do
    d = doc(%{"attributes" => %{"line_score" => 1, "stat_type" => "Hits"}})
    [row] = BoardProjections.rows(d)
    assert row["line_score"] === 1.0
  end
end
