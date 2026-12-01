# MS-ARCHIVE

## HOW TO RUN:

0. put ingest.py in C:/ms-archive

1. get git CMD to upload it to github

2.  run the command: git remote set-url origin https://github.com/YOURNAME/YOURREPOS.git

3.  add the file you want to put in archive.org in C:/ms-archive.

4.  in git CMD, cd to C:\ms-archive

5.  run the command: python ingest.py .<.file_path> .<.category> .<.product> .<.title> .<.custom_ia_identifier> --notes .<.notes> --arch .<.arch> --lang .<.lang> --ver .<.ver> --push

6.  voila, it worked!

# HOW DOES STEP 5 WORK:


.<.file_path>, put in the name of the file: (for eg test.txt) NOTE: name can't contait spaces!

.<.category>, put in anything you like.

.<.product>, put in anything you like.

.<.title>, title of the archive.org thing, put in anything you like.

.<.custom_ia_identifier>, url of the archive.org link: (https://archive.org/details/custom_ia_identifier)

.<. notes>, put in anything you'd like (for the notes system)

.<.arch>, overrides the architecture tag, put in x86, x64, amd64, arm64, ia64  or multi

.<.lang>, overrides the language tag, put in en_US fr_fr Ja_ja etc..

.<.ver>, overrides the version tag, put in anything you'd like

PLEASE NOTE THAT THE NOTES, ARCH, LANG AND VER TAGS CAN BE SKIPPED!

