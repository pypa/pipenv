``inspect_distribution`` now rejects wheels and sdists carrying two
members that land on the same normalized path, where extraction
would keep whichever copy is written last.
