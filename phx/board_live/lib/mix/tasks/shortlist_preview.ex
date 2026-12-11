defmodule Mix.Tasks.BoardLive.ShortlistPreview do
  @shortdoc "Render the phone push offline, from board.db, without deploying"

  @moduledoc """
  What the push WOULD say, computed from the database instead of the live node.

      mix board_live.shortlist_preview
      mix board_live.shortlist_preview --hours 6

  WHY THIS EXISTS. Verifying a change to the recommendation path used to
  require deploying it: the pool lives in
  BoardLive.Recommendations.Universe's ETS, inside the running service, so the
  only way to ask "what would this send" was to restart the service and ask
  it. That makes every experiment cost a deploy, and on a box where deploying
  needs an elevated prompt somebody has to click, it can mean not being able
  to check at all.

  `line_moves` removes that dependency. It already holds the latest state per
  (prop, book) -- the same thing the Universe holds, persisted, because
  BoardLive.MoveRecorder writes it. So the pool can be rebuilt from SQL and
  the real ranking run over it in a throwaway process.

  SAFE TO RUN BESIDE THE LIVE SERVICE, and that is not incidental. This starts
  NOTHING: no ParlaySocket, no Relay, no Archive. The ParlayAPI key permits a
  single collector and a second session is refused outright, so a preview that
  booted the application would not just be wasteful -- it would stop the real
  one collecting. Everything here is a read.

  TWO HONEST APPROXIMATIONS, because the archive does not carry every field
  the live path has:

    * `pp_prob_floor` is not stored, so it is RECONSTRUCTED from `fair_prob`
      and `pp_side` -- see prob_floor/2, which explains why the obvious
      fallback is wrong.
    * `player_team` is not in `line_moves`, so it is joined from `board`.
      A prop whose board row has aged out gets no team and is dropped by
      best_leg_per_player, the same as any other unteamed leg.

  So treat the output as a faithful preview of the RANKING, not as a
  byte-identical copy of what the service would send.
  """
  use Mix.Task

  alias BoardLive.Recommendations.Shortlist

  @default_hours 12

  @impl Mix.Task
  def run(args) do
    {opts, _, _} = OptionParser.parse(args, strict: [hours: :integer])
    hours = opts[:hours] || @default_hours

    # Only the app's own modules are needed, and only for their pure
    # functions. Loading without starting is the whole safety property here.
    Mix.Task.run("app.config")
    Application.ensure_all_started(:exqlite)

    # BoardLive.Board is started -- and ONLY it. It reads board.db and nothing
    # else, so a second copy is harmless, and BoardLive.Recommendations.Flash
    # needs it to see promo lines. Every other child of the supervision tree
    # stays down; ParlaySocket especially, since the ParlayAPI key permits one
    # collector and a second session would stop the live one.
    {:ok, _} = BoardLive.Board.start_link([])
    _ = BoardLive.Board.row_count()

    # Also read-only on board.db, and without it every breakeven falls back to
    # the PUBLISHED payout table -- which is the very inaccuracy the preview
    # is meant to expose. See BoardLive.Recommendations.Quotes.
    {:ok, _} = BoardLive.Recommendations.Quotes.start_link([])

    matches = load_matches(hours)
    flash = BoardLive.Recommendations.Flash.legs()

    Mix.shell().info(
      "pool: #{length(matches)} (prop, book) states from the last #{hours}h" <>
        ", #{length(flash)} promo leg(s)"
    )

    # Named individually because a promo is the single highest-EV thing on the
    # board when one exists, and "it did not appear" has two very different
    # causes -- none offered, or one offered and out-ranked.
    Enum.each(flash, fn l ->
      Mix.shell().info(
        "  promo: #{l.player} #{l.side} #{l.pp_line} #{l.market}" <>
          " (#{round(l.line_edge * 100)}% off)"
      )
    end)

    # WHERE LEGS ARE LOST, stage by stage. "0 plays" has several very
    # different causes -- no team to join on, every game started, nothing
    # clearing breakeven -- and they are indistinguishable from the output
    # alone. Each was a real dead end while building this.
    teamed = Enum.count(matches, &(Map.get(&1, :player_team) not in [nil, ""]))
    legs = BoardLive.Correlation.best_leg_per_player(matches)
    unlocked = Enum.count(legs, &((Map.get(&1, :secs_to_game) || 1) > 0))
    teams = legs |> Enum.map(& &1.team) |> Enum.uniq() |> length()

    Mix.shell().info(
      "  states with a team: #{teamed}/#{length(matches)}" <>
        " -> #{length(legs)} legs (#{unlocked} unlocked, #{teams} distinct teams)"
    )

    shortlist = Shortlist.build(matches)
    {title, body} = Shortlist.to_message(shortlist)

    Mix.shell().info(
      "plays: #{length(shortlist.plays)} " <>
        "(+EV: #{Map.get(shortlist, :positive_count, 0)})\n"
    )

    Mix.shell().info("TITLE: " <> title)
    Mix.shell().info(body)
  end

  defp load_matches(hours) do
    cutoff = System.os_time(:second) - hours * 3600

    # The LATEST row per (projection_id, book) -- the same key the Universe
    # is keyed on, and the same one v_edge_latest uses.
    #
    # THE TIER AND THE TAKEABLE SIDE COME FROM `board`, NOT FROM line_moves, and
    # that distinction is a bug fixed 2026-09-30. line_moves records the state at
    # MATCH TIME and PrizePicks re-tiers lines: projection 15331682 (Drew Doughty,
    # shots on goal 1.5) is `standard` in line_moves and `demon, over-only` on the
    # board right now, so this preview recommended Under on a demon -- a bet that
    # cannot be placed. The join was already here for player_team; it just was not
    # being asked the question that matters.
    #
    # COALESCE so a projection the 36h prune has already dropped keeps its
    # match-time tier rather than vanishing: a stale tier is worse than none only
    # when a current one exists.
    sql = """
    SELECT m.projection_id, m.player, m.player_id, m.league, m.sport,
           m.stat_key, m.market, m.board_line, m.pp_line,
           COALESCE(b.tier, m.tier) AS tier,
           b.wager_sides,
           m.board_source, m.book, m.book_line, m.over_american,
           m.under_american, m.fair_prob, m.edge, m.pp_side, m.start_time,
           b.team AS player_team, b.flash_line
    FROM line_moves m
    LEFT JOIN board b ON b.projection_id = m.projection_id
    JOIN (
        SELECT projection_id, book, MAX(first_seen) AS newest
        FROM line_moves
        WHERE first_seen >= ?
        GROUP BY projection_id, book
    ) latest
      ON latest.projection_id = m.projection_id
     AND latest.book = m.book
     AND latest.newest = m.first_seen
    -- PERIOD MARKETS ARE EXCLUDED HERE TOO, because line_moves is HISTORY.
    -- BoardLive.Matcher stopped producing these, but every NFL1H/NFL1Q row
    -- it matched before that is still stored, and replaying them would show
    -- the preview a board the fixed matcher would never build. A first-
    -- quarter line matched against a full-game quote carried the largest
    -- apparent edge on the board, so leaving them in would keep them at the
    -- top of this output indefinitely.
    WHERE m.league NOT LIKE '%1H' AND m.league NOT LIKE '%1Q'
      AND m.league NOT LIKE '%2H' AND m.league NOT LIKE '%2Q'
      -- STANDARD ONLY, from the board's CURRENT tier. BoardLive.Matcher applies
      -- this live (@default_tiers) and this path did not, so the preview, the
      -- push it renders and run/compare_push.py all saw tiers the running app
      -- would never match.
      AND COALESCE(b.tier, m.tier) = 'standard'
      -- AND THE SIDE MUST BE TAKEABLE. A one-sided row where the recommended
      -- side is the other one is an unplaceable bet; 1,061 standard rows are
      -- over-only. NULL is kept -- the field is absent from some capture paths
      -- rather than false, and dropping it would discard a third of the
      -- standard board.
      AND (b.wager_sides IS NULL
           OR b.wager_sides = 'under_or_over'
           OR (b.wager_sides = 'over' AND m.pp_side = 'Over')
           OR (b.wager_sides = 'under' AND m.pp_side = 'Under'))
    """

    cols =
      ~w(projection_id player player_id league sport stat_key market board_line
         pp_line tier wager_sides board_source book book_line over_american
         under_american fair_prob edge pp_side start_time player_team
         flash_line)a

    BoardLive.Sqlite.query(db_path(), sql, [cutoff], cols)
    |> Enum.map(&to_match/1)
    |> Enum.reject(&is_nil/1)
  end

  defp to_match(r) do
    over = r.fair_prob

    if is_nil(over) or is_nil(r.pp_line) do
      nil
    else
      under = 1.0 - over
      floor = prob_floor(over, r.pp_side)

      %{
        projection_id: r.projection_id,
        player: r.player,
        player_id: r.player_id,
        player_team: r.player_team,
        league: r.league,
        sport: r.sport,
        stat_key: r.stat_key,
        market: r.market,
        pp_line: r.pp_line,
        pp_base_line: r.board_line,
        pp_tier: r.tier,
        board_source: r.board_source,
        book: r.book,
        book_line: r.book_line,
        over_american: r.over_american,
        under_american: r.under_american,
        fair_prob_over: over,
        fair_prob_under: under,
        pp_prob_floor: floor,
        line_edge: r.edge || 0.0,
        pp_side: r.pp_side,
        pp_flash: not is_nil(r.flash_line),
        pp_start_time: r.start_time,
        # RECOMPUTED, not read. The stored countdown was stamped when the row
        # was written, so a state from three hours ago would claim three hours
        # more runway than it has -- and the lock filter would believe it.
        secs_to_game: secs_to_game(r.start_time)
      }
    end
  end

  @doc false
  # THE PROBABILITY OF THE SIDE BEING BET, floored -- not the larger of the
  # two numbers, which is a different question with the same shape.
  #
  # `fair_prob` in line_moves is P(over the BOOK's line). The obvious
  # reconstruction, max(p, 1 - p), silently answers for whichever side happens
  # to be likelier at the book's number, and that is frequently the opposite
  # side from the one being recommended:
  #
  #     Adam Trautman  PP Over 0.5  book 1.5  fair_prob 0.3462
  #       floor for "over 0.5" is P(over 1.5) = 0.3462
  #       max(p, 1-p) gives 0.6538, which is P(UNDER 1.5)
  #
  # P(under 1.5) says nothing whatever about P(over 0.5). Used as the leg
  # probability it nearly doubled it, and six such legs multiplied into a
  # 6-leg reported at +178% EV -- a number produced entirely by this mistake.
  # The live path is unaffected: BoardLive.Matcher computes pp_prob_floor
  # properly and stores it on the match.
  #
  # Monotonicity gives the right answer per side, for a PrizePicks line softer
  # than the book's: P(over a LOWER line) >= P(over the book's), and
  # P(under a HIGHER line) >= P(under the book's).
  def prob_floor(over, "Under"), do: 1.0 - over
  def prob_floor(over, _over_or_nil), do: over

  defp secs_to_game(nil), do: nil

  defp secs_to_game(ts) when is_binary(ts) do
    case DateTime.from_iso8601(ts) do
      {:ok, dt, _} -> DateTime.diff(dt, DateTime.utc_now())
      _ -> nil
    end
  end

  defp secs_to_game(_), do: nil

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
