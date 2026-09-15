defmodule BoardLive.Relay.BoardProjections do
  @moduledoc """
  Parses a /projections JSON:API document into board rows -- a faithful
  port of prediction/pickem_bridge.py's `_projection_rows/1`, same shape
  batch_pickem.parse produces from the scraped board (per that function's
  own comment), so BoardLive.Relay.Store can upsert into data/board.db's
  `board` table exactly like both Python writers already do.

  Deliberately missing two fields `_projection_rows` never extracts
  either: `flash_sale_line_score` and `allowed_wager_types`. That's not
  an omission on this side -- pickem_bridge.py's own live path never
  populates board.db's flash_line/wager_sides columns for the same
  reason, so writing nil for them here matches the real live bridge's
  actual behavior rather than falling short of it. Only
  batch_pickem/parse.py's SCRAPE path (not ported, not needed --
  BoardLive.Board doesn't read those columns) ever fills them in.
  """

  @doc "Board rows from a decoded /projections document, [] on anything unexpected."
  def rows(doc) when is_map(doc) do
    included = index_included(Map.get(doc, "included") || [])

    doc
    |> Map.get("data", [])
    |> List.wrap()
    |> Enum.map(&row(&1, included))
    |> Enum.reject(&is_nil/1)
  end

  def rows(_doc), do: []

  defp index_included(included) do
    included
    |> List.wrap()
    |> Enum.reduce(%{}, fn item, acc ->
      case {Map.get(item, "type"), Map.get(item, "id")} do
        {type, id} when not is_nil(type) and not is_nil(id) ->
          Map.put(acc, {type, to_string(id)}, Map.get(item, "attributes") || %{})

        _ ->
          acc
      end
    end)
  end

  defp row(projection, included) do
    attrs = Map.get(projection, "attributes") || %{}
    line = Map.get(attrs, "line_score")

    if is_nil(line) do
      nil
    else
      rel = Map.get(projection, "relationships") || %{}
      player = related(rel, "new_player", included)
      league_rel = related(rel, "league", included)

      %{
        "projection_id" => to_string(Map.get(projection, "id")),
        "player_display_name" => Map.get(player, "display_name") || Map.get(player, "name"),
        "player_team" => Map.get(player, "team"),
        "league" =>
          Map.get(league_rel, "name") || Map.get(attrs, "league") ||
            Map.get(attrs, "league_ppid"),
        "stat_type" => Map.get(attrs, "stat_type"),
        "line_score" => line * 1.0,
        "tier" => Map.get(attrs, "odds_type") || "standard",
        "status" => Map.get(attrs, "status"),
        "start_time" => Map.get(attrs, "start_time"),
        "is_promo" => !!Map.get(attrs, "is_promo")
      }
    end
  rescue
    _ -> nil
  end

  defp related(rel, name, included) do
    with %{"data" => %{"type" => type, "id" => id}} <- Map.get(rel, name),
         attrs when not is_nil(attrs) <- Map.get(included, {type, to_string(id)}) do
      attrs
    else
      _ -> %{}
    end
  end
end
