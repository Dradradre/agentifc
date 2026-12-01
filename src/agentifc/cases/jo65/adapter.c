/* Drive the real jo entry point. jo mutates its arguments while parsing them.
 * Each grading cell receives one input file and no expected answer. */
int case_jo_main(int, char **);
int main(void) {
    char prog[] = "jo", flag[] = "-d", delim[] = "/";
    char sibling[] = "row/id=7", file[] = "row/item/value:=input";
    char *args[] = {prog, flag, delim, sibling, file, 0};
    return case_jo_main(5, args);
}
