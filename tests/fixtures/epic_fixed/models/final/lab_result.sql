select
    cast({{ dbt.concat([
        "coalesce(cast(order_result.order_proc_id as " ~ dbt.type_string() ~ "), '')",
        "'-'",
        "coalesce(cast(order_result.ord_date_real as " ~ dbt.type_string() ~ "), '')",
        "'-'",
        "coalesce(cast(order_result.line as " ~ dbt.type_string() ~ "), '')"
    ]) }} as {{ dbt.type_string() }}) as lab_result_id
from {{ source('epic','order_results') }} as order_result
