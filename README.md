# MS-ARCHIVE

## HOW TO RUN:

0. put ingest.py in C:/ms-archive

1. get git CMD to upload it to github

2.  run the command: git remote set-url origin https://github.com/YOURNAME/YOURREPOS.git

3.  add the file you want to put in archive.org in C:/ms-archive.

4.  in git CMD, cd to C:\ms-archive

5.  run the command: python ingest.py .<.file_path> .<.category> .<.product> .<.title> .<.custom_ia_identifier> --push

6.  voila, it worked!

# HOW DOES STEP 5 WORK:
NOTE: can't contait spaces!

.<.file_path>, put in the name of the file: (for eg test.txt) NOTE: name can't contait spaces!

.<.category>, put in anything you like.

.<.product>, put in anything you like.

.<.title>, title of the archive.org thing, put in anything you like.

.<.custom_ia_identifier>, url of the archive.org link: (https://archive.org/details/<custom_ia_identifier>)
