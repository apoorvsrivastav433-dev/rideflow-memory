# rideflow-memory
RideFlow answers questions about Bengaluru airport and city ride demand. The first time it sees a slice it computes the answer from 6,745 requests and saves it to Meko. The next time the same slice is asked, in any wording, it answers from Meko memory in one step with no table read. The demo shows the same question twice, side by side.
# RideFlow, with Meko as its memory

A small agent that answers ride-demand questions about Bengaluru airport and city rides, and
remembers what it worked out. The first question on a slice is computed from the data. The next
question on the same slice comes back from Meko's memory, in one step, with no table read.

One file, standard library only, one service: Meko.

```
python3 rideflow.py "how bad is demand from the airport in the evening"
python3 rideflow.py "evening at the airport, how bad is it"
```

## How it works

1. **The question becomes a slice.** Plain words pick out the pickup point and the hours.
   "Airport" and "evening" become Airport pickups, 17:00 to 21:00. A day name works too.
2. **Memory is searched first.** The question goes to Meko's `memory_search`, which ranks the
   memories in the datapack against it and returns the closest ones.
3. **The slice key makes it exact.** Every saved record carries a key such as
   `Airport~17,18,19,20`, plus the data it came from (`data=sample` or the CSV file name). Meko
   finds *similar* records; the key proves the record is for *this* slice, and the data tag stops
   a record saved from the sample answering a question about the real CSV. If either does not
   match, the agent computes.
4. **Compute, answer, save.** On a miss the agent reads the hour table, adds up completed,
   cancelled and no cars, writes the answer, and saves one line to Meko with `memory_add`.
5. **Next time it is cheap.** The same slice, asked in different words, matches the saved record
   and is answered from memory.

## Setup

Python 3.8 or newer. Nothing to install.

1. **Get a Meko key.** Meko portal, Settings, API Keys, Generate API key. It starts `mko_tkn_`.
   The free plan is enough: 10,000 memory adds and 1,000 searches, one-time.

2. **Put the key in an environment variable.** Never in the code, never in the repo.

   ```
   export MEKO_API_KEY=mko_tkn_your_key_here
   ```

   On Windows PowerShell: `$env:MEKO_API_KEY="mko_tkn_..."`.
   For a quick local run you can instead save the key on one line in a file called `.meko_key`
   next to `rideflow.py`. That file is in `.gitignore`. Keep it out of the public repo.

3. **Point it at your datapack.** `MEKO_DATAPACK_ID` defaults to the one this demo was built on.
   Your own datapack id is on its page in the portal, or from
   `curl -s https://api.mekodata.ai/api/v1/datapacks -H "Authorization: Bearer $MEKO_API_KEY" -H "User-Agent: rideflow/1.0"`.

   ```
   export MEKO_DATAPACK_ID=your-datapack-id
   ```

4. **The data.** With no `--csv`, the script builds a sample of 6,745 requests that matches the
   published Uber Request Data totals, so the numbers agree with the real set. To use the real
   file, download Uber Request Data.csv from Kaggle and pass it:

   ```
   python3 rideflow.py --csv "Uber Request Data.csv" "how bad is demand from the city in the morning"
   ```

   The CSV is rolled up once per run into pickup point by hour by status, which is the table the
   agent reads. 6,745 rows become 144 numbers.

## Run it

Two questions, the second a reworded repeat of the first:

```
python3 rideflow.py "how bad is demand from the airport in the evening" "evening at the airport, how bad is it"
```

Real output:

```
Data: 6,745 requests from sample (published totals)

Q: how bad is demand from the airport in the evening
   answered from: computed  (Airport pickups, 17:00 to 21:00)
   1. Read the question and fix the slice: Airport pickups, 17:00 to 21:00.
   2. Searched Meko for this slice (672 ms, 0 records came back).
   3. Meko had nothing for this slice yet.
   4. Read the hour table and added up the three outcomes.
   5. Answered, then saved the record to Meko so the next ask is cheap.

   Airport pickups, 17:00 to 21:00: 910 requests. 329 got a car (36%), 50 were cancelled (5%),
   and 531 found no cars (58%). So 64% went unserved here, against 59% across all Airport
   pickups in the data. The worst hour inside that window is 17:00, at 64% unserved out of
   233 requests.

Q: evening at the airport, how bad is it
   answered from: meko  (Airport pickups, 17:00 to 21:00)
   1. Read the question and fix the slice: Airport pickups, 17:00 to 21:00.
   2. Searched Meko for this slice (541 ms, 1 records came back).
   3. Meko had this slice saved. Answered from the record, nothing recomputed.
```

Then the table:

```
question                                      answered by  turns  table reads  tokens read      time
----------------------------------------------------------------------------------------------------
how bad is demand from the airport in the...  computed         4            1          166   1111 ms
evening at the airport, how bad is it         meko             2            0           70    541 ms

Memory saved 1 table read(s) per repeat question, and 2 turn(s) of the loop.
```

That table is the demo. `--reset` clears this agent's memories in Meko so a recording starts clean:

```
python3 rideflow.py --reset
```

## What a saved record looks like

One line, pipe separated, readable by a person and parseable by code:

```
RIDEFLOW|key=Airport~17,18,19,20|data=sample|pickup=Airport|hours=17,18,19,20|day=-|requests=910|completed=329|cancelled=50|no_cars=531|unserved=64|label=Airport pickups, 17:00 to 21:00|question=how bad is demand from the airport in the evening|answer=Airport pickups, 17:00 to 21:00: 910 requests. ...
```

You can see the same records in Meko's own API, which is the proof the memory is not local:

```
curl -s "https://api.mekodata.ai/api/v1/memories?datapack_id=$MEKO_DATAPACK_ID" \
  -H "Authorization: Bearer $MEKO_API_KEY" -H "User-Agent: rideflow/1.0"
```

## What is missing before this would score well

1. **No model call.** Parsing the question and writing the answer are plain Python, which is why
   the trace is exact. A judge looking for agents that share memory will ask where the model is.
   The honest next step is one LLM call to choose the slice and phrase the answer, with Meko's
   `memory_search` as its only retrieval tool. That is a small change: replace `read_question`
   and `write_answer` with one model call that returns the slice key and the sentence.
2. **One agent, not several.** The theme is memory shared between agents. Two agents on the same
   datapack, one writing what it learns and the other answering from it, would show that. The
   datapack already supports it: `agent_id` is a label, and memories written by one id can be
   read by another.
3. **No live page.** A browser page cannot reach Meko directly: the MCP endpoint refuses browser
   origins with 403 "origin not allowed", and the REST API has no memory add or search. Anything
   on the web needs a small server in between. The submission does not need one if the demo is a
   video of this script running.
4. **Nothing is judged on tokens yet.** The table shows tokens read, turns and table reads because
   those are the things memory changes. If the build adds a model call, log the real token counts
   from the API response and put them in that table.
