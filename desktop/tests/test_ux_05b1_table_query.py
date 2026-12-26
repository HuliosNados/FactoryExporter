from factory_desktop.ui.table_query import row_matches_query


def test_any_column_including_comments_and_data_type():
    row = ['MotorRun', 'Q140.0', 'A140.0', 'BOOL', 'Команда пуска двигателя 2312']
    for term in ('motorrun', 'Q140.0', 'a140.0', 'bool', 'двигателя', '2312'):
        assert row_matches_query(row, term)
    assert not row_matches_query(row, 'Q140.1')


def test_iec_and_german_output_aliases_are_symmetric():
    assert row_matches_query(['Output', 'A 140.0'], 'Q140.0')
    assert row_matches_query(['Output', '%Q140.0'], 'A140.0')
    assert row_matches_query(['Output', 'А140.0'], 'Q140.0')
    assert row_matches_query(['Output', 'Q140.0'], 'A140.0')
    assert not row_matches_query(['Output', 'I140.0'], 'Q140.0')
    assert not row_matches_query(['Output', 'A141.0'], 'Q140.0')


def test_no_unrelated_iec_alias_matching():
    assert not row_matches_query(['QUALIFIER', 'PLC'], 'A100.0')
    assert row_matches_query(['Address', 'Q140.0'], '')
