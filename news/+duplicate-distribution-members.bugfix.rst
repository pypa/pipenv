``inspect_distribution`` now rejects wheels and sdists carrying two
content members that land on the same normalized path, where extraction
would keep whichever copy is written last.
Repeated directory entries remain valid (#7108).
