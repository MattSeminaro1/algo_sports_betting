defmodule BoardLive.Paper do
  @moduledoc """
  The paper record: what the recommender would have placed, and what it paid.

  READ-ONLY, AND IT MIRRORS shared/paperstore.py's ARITHMETIC RATHER THAN
  REDERIVING IT. Python writes `paper_entries` and settles each row; this reads
  the settled columns. It computes only the aggregate -- staked, returned, ROI --
  because an aggregate is a sum and a settlement is a judgement. Re-implementing
  the judgement in Elixir would give two answers to "did this entry win", and the
  one on screen would be the one nobody tested.

  THE THREE THINGS THIS VIEW MUST NOT DO, each because getting it wrong has
  already cost this project a wrong number:

    * COUNT AN UNGRADEABLE ENTRY AS A LOSS. It is unknown, not lost. Including
      unknowns would make the record look worse the less of the board the archive
      can grade, which rewards narrow coverage with a flattering number.
    * PRESENT A LEG RATE AS A RETURN. Goblin legs land 65.9% of the time and a
      3-pick containing one pays 3.5x, which loses. The Performance tab's tier
      rates and this tab's ROI answer different questions.
    * HIDE WHAT IT CANNOT SEE. A low grade% used to mean a flash line, which was
      a settlement bug fixed 2026-09-30 -- grading now compares the actual value,
      which does not depend on the line. What is left is per-league coverage: no
      outcome for that player and date, no outcome feed for esports at all, or a
      season-long total no single game can settle. A table showing only settled
      entries would report the measurable sections and imply the rest were fine.
  """

  # `unresolvable` ADDED 2026-10-07, and it is not a fourth flavour of verdict.
  # won/lost/void are verdicts; `ungradeable` means "no outcome for some leg
  # YET" and is retried on every settle pass; `unresolvable` means a leg can
  # NEVER be dated -- it was recorded before 2026-10-06, so it carries no
  # game_date, and the only thing that could supply one is a `board` row the
  # batch has long since pruned. 19 entries, retried on every pass forever
  # until shared.paperstore.retire_unresolvable stopped it.
  #
  # Kept in `recorded` and out of `settled`, exactly like ungradeable, so
  # grade% still reports what the archive genuinely could not settle. Deleting
  # the rows instead would drive grade% to 100% by construction.
  @statuses ~w(won lost void ungradeable unresolvable)

  def statuses, do: @statuses

  defp db_path, do: Path.join([BoardLive.Agents.root(), "data", "board.db"])

  @doc """
  Every entry, newest slate first. `[]` when the table does not exist yet --
  a fresh checkout has never run `python -m run.paper --record`, and the tab
  must render rather than crash.
  """
  def entries(limit \\ 200) do
    BoardLive.Sqlite.query(
      db_path(),
      """
      SELECT entry_id, slate_date, source, section, confidence, n_legs,
             breakeven, ev_claimed, stake, status, graded_legs, pushed,
             payout, legs_json, COALESCE(trigger, 'push') AS trigger
      FROM paper_entries
      ORDER BY slate_date DESC, entry_id DESC
      LIMIT ?
      """,
      [limit],
      [:entry_id, :slate_date, :source, :section, :confidence, :n_legs,
       :breakeven, :ev_claimed, :stake, :status, :graded_legs, :pushed,
       :payout, :legs_json, :trigger]
    )
  end

  @doc """
  The headline: staked, returned, ROI, over SETTLED entries only.

  Ungradeable entries are reported separately and never folded in -- see the
  moduledoc for why that is not a rounding decision.
  """
  # A SLATE TOO YOUNG TO HAVE SETTLED BIASES THE ROI DOWN, not merely up and
  # down. An all-must-hit entry is LOST the moment one leg is known to have
  # missed and WON only once every leg has an outcome, so while coverage is
  # still arriving the settled set fills with losses and the winners sit in
  # `ungradeable`. Measured 2026-10-11 over 256 entries, win rate by slate age:
  # 6.9% (0-1d), 10.5% (2-3d), 11.9% (4-7d), 16.1% (8d+) -- monotonic, which is
  # the signature rather than noise.
  #
  # Same two days as shared/paperstore.SETTLE_MATURITY_D, and the same value on
  # purpose: this tab and `python -m run.paper` answer the same question, and
  # two surfaces quoting different ROIs for one archive is the drift this repo
  # keeps relearning. If that constant moves, this moves with it.
  @maturity_d 2

  def maturity_d, do: @maturity_d

  def summary(rows) do
    settled =
      rows
      |> Enum.filter(&(&1.status in ~w(won lost void)))
      |> Enum.filter(&mature?/1)

    staked = settled |> Enum.map(&(&1.stake || 1.0)) |> Enum.sum()
    returned =
      settled
      |> Enum.map(&((&1.payout || 0.0) * (&1.stake || 1.0)))
      |> Enum.sum()

    %{
      recorded: length(rows),
      settled: length(settled),
      won: count(settled, "won"),
      lost: count(settled, "lost"),
      void: count(settled, "void"),
      # PENDING, UNGRADEABLE AND UNRESOLVABLE ARE THREE STATES AND THE UI SAYS
      # SO. Pending has never been graded and its games may not have been
      # played. Ungradeable was graded and the archive held nothing for at
      # least one leg YET -- settle_espn and backfill widen coverage daily, so
      # it is retried on every pass. Unresolvable is the only one that means
      # never: a leg with no game_date and no board row left to supply one.
      #
      # THIS COMMENT USED TO SAY ungradeable "means no answer will ever come",
      # which was the opposite of true and contradicted paperstore.pending's
      # own docstring. It is what `unresolvable` now actually means, and the
      # two were worth separating rather than leaving one word doing both jobs
      # badly.
      pending: Enum.count(rows, &is_nil(&1.status)),
      ungradeable: count(rows, "ungradeable"),
      unresolvable: count(rows, "unresolvable"),
      staked: staked,
      returned: returned,
      roi: if(staked > 0, do: returned / staked - 1.0)
    }
  end

  @doc """
  batch vs elixir, in money.

  THE COMPARISON THE OTHER TWO CANNOT MAKE. `push_comparisons` records that the
  two recommenders disagreed and never says who was right; `run/shadow.py`
  answers in LEGS, which does not convert to a return. They also differ
  structurally rather than by a ranking tweak -- Elixir prices off live book
  quotes for the sports it streams, batch off a once-daily match across every
  league -- and they quote different multipliers for the same entry size (6.0x
  against 5.5x). Each entry carries the breakeven it was actually shown, so the
  returns are on each recommender's own terms.
  """
  def by_source(rows) do
    rows
    |> Enum.group_by(& &1.source)
    |> Enum.map(fn {source, group} ->
      s = summary(group)

      %{
        source: source,
        recorded: s.recorded,
        settled: s.settled,
        won: s.won,
        lost: s.lost,
        pending: s.pending,
        ungradeable: s.ungradeable,
        unresolvable: s.unresolvable,
        roi: s.roi,
        gradeable_pct:
          if(s.recorded > 0, do: 100.0 * s.settled / s.recorded, else: 0.0)
      }
    end)
    |> Enum.sort_by(&{is_nil(&1.roi), &1.roi || 0.0})
  end

  @doc """
  The daily push against the simulated bettor, never merged into one figure.

  `push` is what a human was actually sent, including the entries shown under
  breakeven. `auto` is a bot placing every +EV call it saw during the day.
  Summing them would report the maximum of many draws as though it were one
  recommendation -- the max_by(line_edge) failure in a new costume.
  """
  def by_trigger(rows) do
    rows
    |> Enum.group_by(&(&1.trigger || "push"))
    |> Enum.map(fn {trigger, group} ->
      s = summary(group)

      %{
        trigger: trigger,
        recorded: s.recorded,
        settled: s.settled,
        won: s.won,
        lost: s.lost,
        roi: s.roi,
        gradeable_pct:
          if(s.recorded > 0, do: 100.0 * s.settled / s.recorded, else: 0.0)
      }
    end)
    |> Enum.sort_by(& &1.trigger)
  end

  @doc """
  Per section: how much was recorded, how much could be settled AT ALL, and the
  return on what could.

  `gradeable_pct` is the column that matters as much as the ROI. Measured
  2026-09-30 on the first eighteen entries: edge 67%, and 0% for promo, WNBA and
  Dota2 -- at that point because settlement matched the exact line, which a flash
  sale never has. With value-based grading the remaining zeroes are coverage: 33
  of 34 unmatched legs had no outcome recorded for that player on that date.
  """
  def by_section(rows) do
    rows
    |> Enum.group_by(&{&1.source, &1.section})
    |> Enum.map(fn {{source, section}, group} ->
      s = summary(group)

      %{
        source: source,
        section: section,
        recorded: s.recorded,
        settled: s.settled,
        won: s.won,
        lost: s.lost,
        void: s.void,
        pending: s.pending,
        ungradeable: s.ungradeable,
        unresolvable: s.unresolvable,
        roi: s.roi,
        gradeable_pct:
          if(s.recorded > 0, do: 100.0 * s.settled / s.recorded, else: 0.0)
      }
    end)
    # Worst return first, then the sections with no return at all -- an
    # unmeasurable section belongs at the bottom of a table about returns, but
    # it belongs ON it.
    |> Enum.sort_by(&{is_nil(&1.roi), &1.roi || 0.0})
  end

  @doc "Cumulative units returned minus staked, oldest slate first, for a chart."
  def equity_curve(rows) do
    rows
    |> Enum.filter(&(&1.status in ~w(won lost void)))
    |> Enum.sort_by(& &1.slate_date)
    |> Enum.reduce({0.0, []}, fn r, {running, acc} ->
      pnl = (r.payout || 0.0) * (r.stake || 1.0) - (r.stake || 1.0)
      running = running + pnl
      {running, [%{slate: r.slate_date, cumulative: running} | acc]}
    end)
    |> elem(1)
    |> Enum.reverse()
  end

  @doc "The legs of one entry, decoded. `[]` if the JSON is unreadable."
  def legs(%{legs_json: json}) when is_binary(json) do
    case Jason.decode(json) do
      {:ok, legs} when is_list(legs) -> legs
      _ -> []
    end
  end

  def legs(_), do: []

  defp count(rows, status), do: Enum.count(rows, &(&1.status == status))

  # An unparseable or missing slate_date counts as MATURE rather than being
  # dropped: this filter exists to remove a known bias, and silently discarding
  # rows it cannot read would introduce a different one.
  defp mature?(%{slate_date: d}) when is_binary(d) do
    case Date.from_iso8601(d) do
      {:ok, slate} -> Date.diff(Date.utc_today(), slate) >= @maturity_d
      _ -> true
    end
  end

  defp mature?(_), do: true
end
