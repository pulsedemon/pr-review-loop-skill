recommended split (move the listed files into the named sub-prs):

- <split name>: <rationale> (~<estimated_new_loc> new LOC)
  - <file/path/one>
  - <file/path/two>
- <split name>: <rationale> (~<estimated_new_loc> new LOC)
  - <file/path/three>

stays in this pr after the split:

- <file/path/remaining-1>
- <file/path/remaining-2>

> move these files into the new prs, do not re-create them. after each new pr is open, remove the moved files from this branch so this pr shrinks to the residual set above.
