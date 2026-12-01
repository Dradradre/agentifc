set -eu
cp case-source.c jo.c
cc -Os '-DPACKAGE_VERSION="1.4"' -Dmain=case_jo_main -c jo.c -o driver.o
cc -Os -c json.c -o json.o
cc -Os -c base64.c -o base64.o
cc -Os case-adapter.c driver.o json.o base64.o -lm -o candidate
cc -Os '-DPACKAGE_VERSION="1.4"' jo.c json.o base64.o -lm -o jo
