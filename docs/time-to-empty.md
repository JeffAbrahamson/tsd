# Time-to-empty algorithms

The two time-to-empty commands use the same input format but construct
different probability models:

1. `tsd-mc-time-to-empty` samples daily consumption rates from the observed
   history.
2. `tsd-time-to-empty` estimates a latent consumption rate with a Kalman
   filter and simulates that rate as a Gaussian random walk.

In both commands, quantity is denoted by $q$, consumption rate by $r$, and
time in days by $t$. A positive consumption rate reduces the quantity.

## Common input processing

An input observation is a pair

$$
(d_i, q_i),
$$

where $d_i$ is a calendar date and $q_i$ is the observed quantity.

Both commands:

- ignore blank lines, comments, and malformed observations;
- round parsed quantities to integer-valued floats;
- sort observations by date; and
- by default, retain only the last input observation for each date.

With `--keep-same-day`, observations on the same date are retained. Intervals
with zero elapsed time do not contribute a daily rate.

If the last observed quantity is non-positive, both commands report the
series as already empty and do not run a forward simulation.

## `tsd-mc-time-to-empty`

### Historical daily rates

For each pair of consecutive observations, define

$$
\Delta t_i = d_i - d_{i-1}
$$

and

$$
\Delta q_i = q_{i-1} - q_i.
$$

Only intervals with $\Delta t_i > 0$ are considered.

If $\Delta q_i < 0$, the quantity increased. The entire interval is
classified as a refill interval and excluded from the historical sampling
population.

Otherwise, the interval contributes the daily rate

$$
r_i = \frac{\Delta q_i}{\Delta t_i}.
$$

The rate $r_i$ is inserted into the historical population once for every
day in the interval. An interval of length $\Delta t_i$ therefore contributes
$\Delta t_i$ copies of $r_i$. This makes the unweighted probability of
selecting an interval rate proportional to the interval's duration.

A flat interval has $\Delta q_i = 0$, so it contributes zero-valued daily
rates.

### Recency weighting

Each historical daily rate is associated with its calendar day. Let $a_j$
be the age of historical day $j$, measured backward from the date of the
latest observation. Its unnormalized sampling weight is

$$
\widetilde{w}_j =
1 + A \exp\left(-\frac{1}{2}
                    \left(\frac{a_j}{\sigma}\right)^2\right),
$$

where:

- $\sigma$ is `--recency-sigma`, in days; and
- $A$ is `--recency-amplitude`.

The defaults are $\sigma=60$ days and $A=1$. The constant term gives every
historical day a baseline weight of 1. The Gaussian term adds $A$ at age
zero and approaches zero as age increases.

The weights used for sampling are normalized:

$$
w_j = \frac{\widetilde{w}_j}
           {\sum_k \widetilde{w}_k}.
$$

When $A=0$, all included historical days have equal weight.

The reported historical mean is

$$
\overline{r} = \frac{1}{m}\sum_{j=1}^{m} r_j,
$$

where $m$ is the number of included historical days. The reported
recency-weighted mean is

$$
\overline{r}_w = \sum_{j=1}^{m} w_j r_j.
$$

### Forward simulation

Each simulation starts at the last observed quantity:

$$
Q_0 = q_{n-1}.
$$

For each future whole-day step $k$, the program independently samples an
index $J_k$ with

$$
\Pr(J_k=j)=w_j
$$

and updates the simulated quantity by

$$
Q_k = Q_{k-1} - r_{J_k}.
$$

Sampling is with replacement. Samples are independent between future days
and between simulation paths.

The hitting time is the first whole-day step at which the quantity is
non-positive:

$$
T = \min\{k : Q_k \leq 0\}.
$$

The default number of simulation paths is 20,000. The simulation runs for
`--max-days` plus $g$ days, where $g$ is the gap from the last reading to
the as-of date (see
[Counting from the as-of date](#counting-from-the-as-of-date)). A path that
does not reach zero by then is right-censored and represented internally by
infinity.

If every historical daily rate is zero, every non-empty simulation is
censored.

If the current quantity is positive but there are no usable non-increasing
intervals, the command reports an error rather than running a simulation.

### Limitations

Each simulated day draws its rate independently of every other day. The
day-to-day variation is realistic, but a lasting change in the rate is
not represented. Examples are a guest staying for a month, a change in
habit or a seasonal pattern. Over $h$ days, the spread of total
consumption therefore grows only like $\sqrt{h}$, whereas a rate that
stays high or low for weeks makes it grow almost like $h$. The forecast
distribution is accordingly too narrow at long horizons. Recency weighting
moves the centre of the rate distribution towards recent behaviour, but it
does not widen the forecast.

A possible remedy is to sample runs of consecutive historical days rather
than single days (a block bootstrap of the rate history), so that
persistent periods carry forward into the simulation. The backtest's
lead-time bands should show whether this matters in practice (see
[Lead time](#lead-time)).

## `tsd-time-to-empty`

### Consumption-only observation series

The state-space command first replaces raw quantity changes with non-negative
consumption increments:

$$
c_i = \max(q_{i-1}-q_i, 0).
$$

An increase in the raw quantity therefore contributes $c_i=0$. Unlike the
empirical command, the corresponding time interval remains in the
state-space observation sequence as an interval with no decrease.

The program constructs an adjusted quantity series $z_i$, anchored at the
last raw observation:

$$
z_{n-1}=q_{n-1},
$$

$$
z_{i-1}=z_i+c_i.
$$

Equivalently,

$$
z_i=q_{n-1}+\sum_{j=i+1}^{n-1}c_j.
$$

The adjusted series is non-increasing and preserves every observed decrease
while removing every observed increase.

### Initial rate and covariance

For every positive adjusted decrease over a positive-length interval, the
program computes

$$
\rho_i = \frac{z_{i-1}-z_i}{t_i-t_{i-1}}.
$$

The initial rate estimate is the median of the positive $\rho_i$. If there
are no positive rates, the initial rate is $10^{-6}$.

The initial state and covariance are

$$
\widehat{x}_0 =
\begin{bmatrix}
z_0 \\
\widehat{r}_0
\end{bmatrix},
\qquad
P_0 =
\begin{bmatrix}
10^2 & 0 \\
0 & 1^2
\end{bmatrix}.
$$

The state vector contains quantity and consumption rate:

$$
x_i =
\begin{bmatrix}
q_i \\
r_i
\end{bmatrix}.
$$

### State transition model

For an observation interval, the filter uses

$$
\Delta t_i=\max(t_i-t_{i-1},10^{-9}).
$$

The transition matrix is

$$
F_i =
\begin{bmatrix}
1 & -\Delta t_i \\
0 & 1
\end{bmatrix}.
$$

The process covariance is

$$
Q_i =
\begin{bmatrix}
\sigma_q^2\Delta t_i & 0 \\
0 & \sigma_r^2\Delta t_i
\end{bmatrix},
$$

where $\sigma_q$ is `--sigma-q` and $\sigma_r$ is `--sigma-r`.
Their defaults are 0.25 and 0.50 per square root day, respectively.

Thus the state model is

$$
x_i = F_i x_{i-1} + \eta_i,
\qquad
\eta_i \sim \mathcal{N}(0,Q_i).
$$

The rate component is a random walk. The quantity component decreases by the
rate multiplied by elapsed time and has independent process noise.

### Observation model and Kalman update

Only quantity is observed:

$$
z_i = Hx_i+\epsilon_i,
\qquad
H =
\begin{bmatrix}
1 & 0
\end{bmatrix},
\qquad
\epsilon_i\sim\mathcal{N}(0,\sigma_z^2),
$$

where $\sigma_z$ is `--sigma-z`.
Its default is 0.50.

For each observation after the first, the prediction step is

$$
\widehat{x}_i^- = F_i\widehat{x}_{i-1},
$$

$$
P_i^- = F_iP_{i-1}F_i^\mathsf{T}+Q_i.
$$

The innovation, innovation variance, and Kalman gain are

$$
y_i=z_i-H\widehat{x}_i^-,
$$

$$
S_i=HP_i^-H^\mathsf{T}+\sigma_z^2,
$$

$$
K_i=P_i^-H^\mathsf{T}S_i^{-1}.
$$

The state update is

$$
\widehat{x}_i=\widehat{x}_i^-+K_i y_i.
$$

The covariance is updated in Joseph form:

$$
P_i=(I-K_iH)P_i^-(I-K_iH)^\mathsf{T}
    +K_i\sigma_z^2K_i^\mathsf{T}.
$$

After the last update, the estimated rate is bounded below by zero. The
quantity component of the state mean is then replaced by the last raw
observed quantity $q_{n-1}$. The covariance remains the covariance produced
by the Kalman filter.

With only one observation, the program uses the observed quantity, the
fallback initial rate, and the initial covariance without running update
steps.

### Forward simulation

For each simulation path, the initial state is sampled from the filtered
Gaussian:

$$
x_0^{(s)}\sim
\mathcal{N}\left(
\begin{bmatrix}
q_{n-1}\\
\widehat{r}_{n-1}
\end{bmatrix},
P_{n-1}
\right).
$$

Let $\delta$ be `--dt-forward`. At each forward step, independent Gaussian
increments are drawn:

$$
\xi_{r,k}\sim\mathcal{N}(0,\sigma_r^2\delta),
$$

$$
\xi_{q,k}\sim\mathcal{N}(0,\sigma_q^2\delta).
$$

The rate is updated first:

$$
R_k=R_{k-1}+\xi_{r,k}.
$$

Unless `--allow-negative-rate` is set, the rate is then bounded by
`--min-rate`:

$$
R_k \leftarrow \max(R_k,r_{\min}).
$$

The same bound is applied to the initially sampled rate. With
`--allow-negative-rate`, neither bound is applied.

The defaults are $\delta=1$ day and $r_{\min}=0$.

The quantity update is

$$
Q_k=Q_{k-1}+\xi_{q,k}-R_k\delta.
$$

The reported hitting time for a path is the first discrete step at which

$$
Q_k\leq 0,
$$

namely

$$
T=k\delta.
$$

With $g$ the gap from the last reading to the as-of date (see
[Counting from the as-of date](#counting-from-the-as-of-date)), the number
of forward steps is

$$
\left\lceil
\frac{\text{max-days} + g}{\delta}
\right\rceil.
$$

A path that does not reach zero during those steps is right-censored and
represented internally by infinity.

## Reported distributions

### Counting from the as-of date

Both models simulate forward from the date of the last reading, $d_{n-1}$.
That is the only date at which the state is known. A forecast is usually
viewed later, on some date $d_*$: today by default, or the date given with
`--as-of`. Readings dated after $d_*$ are ignored, so an earlier `--as-of`
shows the forecast as it would have been made on that date. The commands
say how many readings they ignored. The display
subtracts the gap

$$
g = d_* - d_{n-1}
$$

from every simulated hitting time, and shows the calendar date next to
each quantile. A negative value means that simulated path emptied that many
days before $d_*$. The commands report $\Pr(T \le g)$, the fraction of
paths that are already empty on $d_*$, as its own figure. The shift does
not change the model, only where days are counted from. The simulation
runs for `--max-days` plus $g$ days, so the horizon, like everything else
displayed, is counted from $d_*$. In multi-file
mode, the summary table shows $g$ as `gap` and $\Pr(T \le g)$ as
`P(empty)`.

The histogram starts at day 0, or earlier if some paths are already empty.
`--hist-min` overrides that.

### Censored paths

Quantiles are computed from all simulated paths, censored ones included.
This makes them quantiles of the *unconditional* distribution of $T$. A
quantile that falls among the censored paths lies beyond the horizon and is
shown as `>N`, where $N$ is `--max-days`. The histogram shows finite
hitting times only, and the number and percentage of censored paths are
reported separately.

The default quantiles are 10%, 25%, 50%, 75%, and 90%. The default number of
simulation paths is 20,000, and the default forward horizon is 3,650 days.

## Backtesting the forecasts

This section describes how `--backtest` evaluates both commands. It asks
one question: if we had run the forecast at some past date, how well would
its predicted distribution have matched what actually happened? It is
written for a reader who knows distributions, CDFs, quantiles, Monte Carlo
simulation and the bootstrap, but who has not necessarily studied survival
analysis or forecast verification.

Two parts of the design below are not implemented yet: the paired
comparison of the two commands on the same origins, and the check of
`tsd-time-to-empty` on data generated from its own assumptions.

### Running a backtest

```bash
tsd-time-to-empty --backtest toothpaste
tsd-mc-time-to-empty --backtest toothpaste coffee flour
```

Model options such as `--sigma-r` or `--recency-sigma` apply as usual, so
the same command compares settings. With `--backtest`, `--nsims` defaults
to 2,000 rather than 20,000, because every origin needs its own forecast.
`--min-intervals` (default 3) sets how much history an origin needs, and
`--as-of` limits the data to readings up to that date; the report says
how many later readings it ignored. The display options (`--bins`,
`--quantiles`, `--fractional`, `--hist-min`, `--auto-size`) do not apply
to a backtest and are rejected with `--backtest`.

For each series, the report gives:

- the number of origins, how many have run out since, and the bootstrap
  block length;
- for the time to empty: the mean log score and mean PIT with bootstrap
  intervals, the coverage of the 50% and 80% intervals, and PIT
  histograms for all origins and for those that have run out;
- for the quantity at later readings: CRPS, mean PIT and coverage by lead
  time.

With a single series, a line per origin follows, showing the forecast
median and 80% interval, the interval in which the series ran out, and
the scores. With several series, a pooled calibration summary comes last.

### Forecast date

The backtest uses the `--as-of` date (see
[Counting from the as-of date](#counting-from-the-as-of-date)): a
forecast "made on date $o$" uses only readings dated $o$ or earlier.
Origins are reading dates, so in the backtest $g = 0$.

### Why not ordinary cross-validation or the jackknife

k-fold cross-validation removes random observations and predicts them from
all the rest, including later readings. For a time series, that lets the
model see the future, and the results are optimistic. The jackknife
estimates the bias and variance of a statistic. It does not test whether
forecasts are calibrated.

The standard approach for time series is **rolling-origin evaluation**, also
called backtesting:

1. Choose a forecast origin $o$, a past reading date.
2. Discard every reading dated after $o$.
3. Run the forecast exactly as the command would have done on that day.
4. Compare the forecast distribution with the readings that followed $o$.
5. Repeat for many origins and summarise the results.

By default, every reading date is an origin, provided there are enough
earlier readings to fit the model: by default, at least three usable
intervals. The minimum can be changed but never below one, because
`tsd-mc-time-to-empty` cannot forecast without a usable interval. Origins
whose reading is $\le 0$ are skipped, because the commands report "already
empty" and make no forecast. So is a reading followed by another on the
same day: the later reading supersedes it, and forecasts in whole days
could not anticipate it. The jackknife and
bootstrap return later, in
[Uncertainty in the summary scores](#uncertainty-in-the-summary-scores).

### What is being forecast

Both commands answer this question: *given this quantity on this date, if I
don't refill, when will I run out?* The forecast assumes no refill. To
evaluate it, the backtest needs the same no-refill version of what actually
happened.

### The no-refill series

A refill shows up as a rise between two consecutive readings. For an origin
$o$, the backtest builds a **no-refill series** for the readings after $o$.
It subtracts every rise that occurs after $o$ from all later readings:

$$
\tilde q_i = q_i - \sum_{\substack{o < d_j \le d_i \\ q_j > q_{j-1}}}
                    (q_j - q_{j-1}).
$$

This is the quantity that would have remained if each refill had not
happened while consumption continued as it actually did. It can go
negative, which means "would have run out". Before the first refill after
$o$, $\tilde q_i = q_i$. A real zero reading is already $\le 0$ and needs
no adjustment.

Two assumptions are built in.

**No consumption across a refill interval.** Subtracting the whole rise
treats the interval that contains a refill as having no consumption. The
reading on the day before the refill and the reading after it differ by
the amount added minus whatever was used in between. The no-refill series
therefore overstates the quantity by that consumption and runs out too
late by the corresponding number of days.

In practice the error is small. The usual convention is that, on the day
of a refill, the quantity found just before refilling is recorded against
the previous day, and the refilled quantity against the refill day. The
refill interval is then one day long, and its pre-refill reading was
really taken at the refill. Consumption across the interval is close to
zero, and the error is at most about one day's consumption per refill.
Imputing consumption over the interval, for example at the observed rate
on either side, would correct for one day that was probably not consumed,
so the backtest does not impute. Series where refills follow long gaps
without a reading are the exception. Their outcomes run out late by up to
the consumption over each such gap.

This assumption is not neutral between the two models. `tsd-time-to-empty`
fits its model to a consumption-only series built the same way, up to a
constant shift (see
[Consumption-only observation series](#consumption-only-observation-series)),
so it also treats refill intervals as having no consumption.
`tsd-mc-time-to-empty` leaves refill intervals out of its rate population
instead. Where refill intervals are long, the outcome shares
`tsd-time-to-empty`'s slow-rate bias, and comparisons favour that model.
Under the one-day convention, the effect is negligible.

**Consumption does not depend on how much is left.** In reality, people may
ration when stock is low and use more freely after a refill. The no-refill
series replays the consumption that actually happened after the refill. If
consumption really does depend on the stock level, it shows the series
lasting a different time than it would have. This cannot be checked from
the data. It is the same assumption both forecasting models already make.

### What actually happened: censoring

The outcome is the hitting time $T$: the number of days from $o$ until the
no-refill quantity reached zero. Even with refills removed, we rarely
observe $T$ exactly, because readings are occasional and a zero may be
noticed late. Below, $a$, $b$ and $c$ are reading dates expressed as days
after $o$. Each origin's outcome is one of two kinds.

**Interval-censored (resolved).** The first no-refill reading after $o$
that is $\le 0$ is $b$ days after $o$. The reading before it was positive
and is $a$ days after $o$, where $a = 0$ if that reading is the origin
itself. The emptying date lies somewhere in between:

$$
a < T \le b.
$$

A zero noticed late simply widens the interval. It does not mean the
series emptied on day $b$.

**Right-censored (unresolved).** The data ends before the no-refill
quantity reaches zero. If the last reading is $c$ days after $o$, all we
know is

$$
T > c.
$$

Censored outcomes are well known from survival analysis. In medical trials,
for example, a patient may leave the study before the event of interest
occurs.

Readings are rounded to integers, so a recorded 0 means the quantity was
below ½, not that it was at or below 0 as the model's hitting time
requires. The mismatch is at most half a unit. In days, that is half a unit
divided by the daily rate, which is negligible unless consumption is very
slow.

The methods below also assume that *when* readings are taken does not
depend on $T$. That is not quite true: a zero is recorded when it is
noticed, and the reading before a refill is prompted by low stock. Both
effects are probably small, but they slightly distort where $T$ falls
within $(a, b]$.

For `tsd-time-to-empty` there is a further mismatch. Its forecast counts
the series as empty when the true quantity reaches zero, but under its
own observation noise $\sigma_z$ a reading of 0 can arrive while the true
quantity is still a little above zero. For a series used slowly, with a
daily rate comparable to $\sigma_z$, this pushes its hitting-time PIT
towards 0, as if it ran out earlier than forecast, even when the model is
right.

### Why refills must not be treated as censoring

Without the no-refill series, a refill would end the observation with
"$T > c$". That censoring would be *informative*: you refill *because*
stock is low, so a refill is evidence that $T$ was close. Survival methods
assume that the reason we stopped watching has nothing to do with when the
event would have happened.

For a series that is always refilled early, the damage would be severe. The
score for "$T > c$" is the probability the forecast gave to that event, and
a forecaster that always says "never runs out" gives it probability 1 on
every origin, so it would get a perfect score. Keeping only the cycles that
did run out is no better. Those are the cycles where consumption was faster
than usual or nobody was watching, so that choice favours forecasts that
empty early.

The no-refill series avoids both problems. Only the end of the data is left
as censoring, and the end of the data has nothing to do with stock levels.
Right-censored origins are those close to the end of the data. They are
still scored, but their share is reported, because a model can look good by
saying "a long time" to origins whose outcome is not yet known.

### Turning a forecast into a CDF

The backtest uses two families of score:

- **Hitting-time scores** answer the question we actually care about. They
  compare the forecast distribution of $T$ with the observed interval.
- **Quantity scores** compare the forecast distribution of the quantity
  with each later no-refill reading. They give many more data points, show
  how accuracy changes with lead time, and depend less on exactly when the
  series ran out.

Each model produces a set of simulated paths. For any future day $h$, the
quantities $Q^{(1)}_h, \dots, Q^{(N)}_h$ along those paths form an empirical
predictive distribution. A path that has already emptied counts as $Q \le 0$.
Both simulators record $Q$ at the lead times being scored, so each lead time is
a simulation step: with `--backtest`, `--dt-forward` must divide one day. The
simulated hitting times $T^{(1)}, \dots, T^{(N)}$ do the same for $T$. Their
empirical CDF is

$$
\widehat{F}(t) = \frac{1}{N}\#\{s : T^{(s)} \le t\},
$$

and censored paths, with $T^{(s)} = \infty$, count as never being $\le t$.
Beyond the horizon, $\widehat{F}$ is only known to lie between its value
at the horizon and 1, since the forecast does not say when its censored
paths would have emptied. An outcome that reaches past the horizon is
scored with that wider bracket.

This is the *unconditional* distribution of $T$, the same one whose
quantiles the commands display (see [Censored paths](#censored-paths)),
so the backtest evaluates exactly what the commands report.

Simulated probabilities can be exactly 0 or 1 even when the true
probability is merely small. Every probability used in a log score is
therefore clamped to $[1/(N+1),\, N/(N+1)]$. This is a practical fix, not
part of the scoring rule. It caps the penalty at $\log(N+1)$, about 9.9
nats for $N = 20{,}000$, so models are only comparable when they are run
with the same $N$.

Quantity scores compare quantities clipped at zero: the forecast
$\max(Q, 0)$ against the observation $y = \max(\tilde q, 0)$. A real
series that is empty and not refilled stops falling, but it is known to be
0, and the clipped no-refill series is 0 from then on too. So every
no-refill reading up to the end of the data can be scored, including those
after the series first reaches zero. The clipped forecast has a point mass
at 0 of at least $\Pr(T \le h)$.

Readings are rounded to integers on input. For the randomised quantity PIT
described below, a reading $y > 0$ is therefore treated as the interval
$y - \tfrac12 \le Q < y + \tfrac12$, and a reading $y = 0$ as
$\max(Q, 0) < \tfrac12$. CRPS uses $y$ itself.

For `tsd-time-to-empty`, the predicted *reading* also includes the
observation noise $\varepsilon \sim \mathcal{N}(0, \sigma_z^2)$ that the
model assumes. The order matters: a path with $T \le h$ gives a reading of
exactly 0, and every other path gives $\max(Q_h + \varepsilon, 0)$. Noise
can push a surviving path to 0, so the point mass at 0 can exceed
$\Pr(T \le h)$. The empirical model has no observation-noise term, so its
readings are compared with the simulated quantity directly.

### Proper scoring rules

A **scoring rule** gives a number to a probabilistic forecast once the
outcome is known. A rule is **proper** if a forecaster gets the best
expected score by reporting what it actually believes. Under an improper
rule, a forecaster can do better by making its forecasts sharper or vaguer
than it believes, and model comparison stops meaning anything. Both rules
below are proper. In this document, lower scores are better.

**Log score.** This is the negative log of the probability the forecast gave
to the event that happened:

$$
S_{\log} = -\log \widehat{\Pr}(\text{observed event}).
$$

For hitting times, the event is $a < T \le b$ or $T > c$. This is the
censored-data likelihood, so the same formula handles every case. It is
measured in nats. If model A's mean log score is 0.3 lower than model B's,
A gave the observed outcomes about $e^{0.3} \approx 1.35$ times as much
probability on average (a geometric mean). The log score penalises
overconfidence heavily: a forecast that called the outcome nearly
impossible gets a very large penalty.

The log score is used for hitting times. Quantity readings use CRPS
instead. The empirical model's simulated quantities fall on a lattice of
few distinct values, so a reading's half-unit rounding interval often gets
no simulated mass and the score hits the clamp. Meanwhile, the observation
noise in `tsd-time-to-empty` smooths its predictive distribution. A
quantity log score would therefore mostly measure that difference, not
forecast quality.

**CRPS (continuous ranked probability score).** This measures the distance
between the forecast distribution and the observation $y$:

$$
\mathrm{CRPS}(F, y) = \mathbb{E}\lvert X - y\rvert
                      - \tfrac12\,\mathbb{E}\lvert X - X'\rvert,
$$

where $X$ and $X'$ are independent draws from the forecast. It is computed
directly from the simulated paths. It is in the same units as the quantity,
it rewards forecasts that are both close and tight, and it tolerates
occasional surprises better than the log score. It reduces to the absolute
error when the forecast is a single point. Because it has units, CRPS
values can be compared between models on the same series, but not across
series.

Quantity scores are averaged first within each origin, then across origins,
so origins followed by many readings do not dominate the result.

### Calibration: the PIT histogram

A score says which forecast is better. It does not say what is wrong with a
forecast. The **probability integral transform** (PIT) does. If $F$ is the
forecast CDF and $y$ the outcome, then

$$
u = F(y).
$$

If forecasts are calibrated, meaning that events forecast at $p\%$ happen
$p\%$ of the time, then $u$ is uniform on $(0, 1)$. A histogram of the $u$
values across origins shows how forecasts go wrong:

| PIT histogram shape | Meaning |
|---|---|
| Flat | Calibrated |
| U-shaped (mass at both ends) | Too confident: outcomes land in the tails too often |
| Hump in the middle | Too cautious: intervals are wider than necessary |
| Mass near 0 | Outcomes come *earlier or lower* than forecast |
| Mass near 1 | Outcomes come *later or higher* than forecast |

For hitting times, the mean PIT gives a direct answer to whether the model
predicts emptying too early or too late. A mean below ½ means the series
ran out earlier than forecast. A mean above ½ means it lasted longer.

With censored or rounded outcomes, $y$ is only known to lie in an interval
$(a, b]$. Then $u$ is only known to lie in $(F(a), F(b)]$. The **randomised
PIT** draws $u$ uniformly from that interval. If the forecast is
calibrated, the result is still uniform. For a right-censored outcome, the
interval is $(F(c), 1]$. If the forecast gave the observed interval no
simulated mass, the PIT interval has zero width and $u$ is that single
value.

A right-censored origin with a small $F(c)$ contributes an almost
uniformly random $u$. When many origins are censored, the histogram looks
flat whatever the forecast quality. The backtest therefore also shows the
histogram for resolved origins only, and reports the censored share next
to it. A flat histogram means little when that share is high.

### Interval coverage

The simplest check: did the outcome fall inside the forecast's central
50% interval half the time, and inside its 80% interval 80% of the time?
Coverage is just the PIT histogram summarised as two intervals, but it is
the easiest result to explain.

Censored outcomes cannot simply be dropped when the answer is unknown.
A right-censored outcome can only ever be decided as a miss, so dropping
the undecided ones biases coverage downwards. Each origin instead
contributes the *expected* hit: the fraction of its PIT interval
$(F(a), F(b)]$ that lies inside $[0.25, 0.75]$ for the 50% interval, or
inside $[0.1, 0.9]$ for the 80% interval. A zero-width PIT interval counts
as a hit exactly when its single value lies inside the band. If the
forecast is calibrated, the average is the nominal coverage.

### Lead time

A forecast for three days ahead and one for three months ahead are
different tasks, and the time-to-empty question depends mostly on the long
horizon. Quantity scores and quantity PIT values are therefore also
reported in lead-time bands (for example 1–7, 8–30 and over 30 days). A
model can be calibrated at short range and overconfident at long range.
The likely cause differs between the models:

- In `tsd-time-to-empty`, it usually means $\sigma_r$ is too small, so the
  rate is not allowed to drift enough.
- In `tsd-mc-time-to-empty`, each day's rate is drawn independently, so
  the uncertainty in total consumption grows only with the square root of
  the horizon. A lasting change in the rate (a guest staying for a month,
  a change in habit) is not represented. Recency weighting does not
  correct for this. Systematic long-range overconfidence in this model
  points to that structural limitation rather than to a parameter setting
  (see [Limitations](#limitations)).

From each origin, quantity scores use every no-refill reading up to the
end of the data, clipped at zero as described above. Stopping at the first
zero instead would make whether a long-lead reading is scored depend on
the outcome. Only slow-consumption periods would reach long lead times, so
even calibrated forecasts would look too pessimistic at long range.

Readings more than twice the typical time to empty after the origin are not
scored, however. By then almost every forecast path and almost every no-refill
reading is at zero. Such readings say little about forecast quality, but in a
long series they would far outnumber the others and dominate the averages. The
cut-off is a single number for each series, taken from the forecasts and not
from any outcome, so it does not select readings by what happened. A first pass
makes the forecasts without recording any readings, to fix the cut-off before
any reading is scored. The typical time to empty is the median, over origins,
of the forecast median, with medians beyond the horizon counted as the
largest. When it is itself beyond the horizon, every reading within the
horizon is scored and the bootstrap uses a single block. To bound the
cost, at most 200 readings per origin are scored. When there are more,
an evenly spaced selection by lead time is scored; it does not depend on
the outcome either.

### Origins are not independent

Neighbouring origins usually share the same outcome. Their scores and PIT
values are strongly correlated. Twenty origins that share one outcome carry
little more information than one or two. Formal tests that assume
independence, such as a Kolmogorov–Smirnov test for PIT uniformity, give
misleadingly small p-values here.

The no-refill series makes this worse for series that are refilled early.
An origin's outcome can lie several refills later. Origins in consecutive
cycles then share most of the readings that determine their outcomes.
Treating each refill cycle as an independent unit would be badly wrong
for such series.

### Uncertainty in the summary scores

To put an interval on a mean score, or on the difference between two
models' mean scores, the backtest uses a **moving-block bootstrap** over
time. It resamples runs of consecutive origins. Origins are irregularly
spaced, so blocks are defined by calendar span: a block is every origin
within the typical time to empty of a randomly chosen origin. Blocks are
drawn until the resample is as large as the data, and the 2.5% and 97.5%
points of 1,000 resampled means give a 95% interval. Each block then
contains most of the correlation between the origins in it. Leaving out
one block at a time (the jackknife, applied to blocks) is a reasonable
alternative, and it shows whether the result depends on a single period.

Both methods need many blocks. A series spanning fewer than five typical
times to empty does not have enough. Its intervals are unreliable and are
reported as such.

When comparing the two commands, or two parameter settings, both are scored
on the same origins, and the comparison uses the per-origin difference in
score. These *paired* differences remove most of the variation between
origins and are much more precise than comparing two separate averages.

Many series are short relative to their time to empty. The honest
conclusion is often "no evidence of miscalibration, but wide uncertainty",
and the report says so rather than quoting a precise p-value. Pooling PIT
values across all series in the series directory gives a stronger overall
test of each model. Per-series results remain the right basis for
per-series settings.

### Tuning parameters

The backtest scores could be used to choose $\sigma_r$, $\sigma_q$,
$\sigma_z$, the recency $\sigma$ or the amplitude $A$. If the same origins
are used both to choose the parameters and to report how good they are,
the reported score is optimistic. Parameters should therefore be chosen on
earlier origins and evaluated on later ones. Tuning is not part of the
first version.

### Checking the backtest itself

The backtest machinery is tested with an *oracle* forecaster. It
generates synthetic series from known parameters and forecasts by
simulating the true process exactly, starting from the true quantity at
the origin. Its consumption comes in whole units, so its readings are
exact even though readings are treated as rounded, and they carry no
noise. Its quantity stays at 0 once it gets there, and each series runs
to a fixed end date rather than stopping when it runs out. Otherwise the
observed interval would not be exactly the interval around the true $T$,
or the end of the data would depend on the outcome, and even a perfect
forecaster would look biased. Under those conditions, the oracle's pooled
PIT histogram must be uniform and its coverage nominal, within sampling
error. Any deviation is a bug in the backtest. Rounding and noise belong
in the model-on-own-data check that follows, which already allows a
tolerance.

Each model is then checked separately on long synthetic series generated
from its own assumptions, with an explicit tolerance. So far only
`tsd-mc-time-to-empty` has this check: with a reading every day, its
historical rates are real days' consumption. Even then, ignoring the error
in its estimated rate distribution widens the real spread by roughly
$\sqrt{1 + \text{days left} / \text{days of history}}$, so the check uses
long histories and expects 80% intervals to cover somewhat less than 80%.
Neither model is exactly calibrated even on its own data:

- Both ignore the uncertainty in their estimated parameters, so both are
  somewhat overconfident on short histories.
- `tsd-time-to-empty` also replaces the filtered quantity with the last
  reading, bounds the rate below and rounds its inputs.

This check separates "the backtest is broken" from "the model is slightly
miscalibrated".

Small, hand-built series check the no-refill adjustment and the outcome
classification. They cover resolved intervals, late zero readings, refills
before and after the origin, and unresolved outcomes.

A further synthetic test adds refills to the oracle's consumption, using a
rule driven by the stock level (refill when below a threshold), as in real
use. In the first run, the reading before a refill and the reading after
it are taken on the same day, with nothing used in between. (The commands
keep both only with `--keep-same-day`.) Under that condition the no-refill
series is exact, and calibration must match that of the same series
without refills. With a day or more between the two readings, the
no-refill series misses that interval's consumption whatever is done. A
second run, with the refill reading four days later, must show the
expected late bias.
