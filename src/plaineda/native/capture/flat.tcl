proc pe_cs {} {return [DboTclHelper_sMakeCString]}
proc pe_cv {value} {return [DboTclHelper_sGetConstCharPtr $value]}
proc pe_name {object} {set value [pe_cs];$object GetName $value;return [pe_cv $value]}
proc pe_fact {kind args} {
 set fields [list PLAINEDA_FLAT $kind]
 foreach value $args {binary scan [encoding convertto utf-8 $value] H* encoded;lappend fields $encoded}
 puts [join $fields "\t"]
}
proc pe_pin {kind port group} {
 global status
 set parent [DboOccurrenceToDboInstOccurrence [DboBaseObjectToDboOccurrence [$port GetParent]]]
 set pin [$port GetPortInst $status]
 if {$pin eq "NULL"} {error FLAT_PIN_MISSING}
 set name [pe_cs];set number [pe_cs];set member [pe_cs]
 $port GetEffectivePropStringValue [DboTclHelper_sMakeCString Name] $name
 $port GetEffectivePropStringValue [DboTclHelper_sMakeCString Number] $number
 if {[$port GetObjectType] == $::DboBaseObject_PORT_BUS_MEMBER_OCCURRENCE} {
  set bus_member [DboPortOccurrenceToDboPortBusMemberOccurrence $port]
  $bus_member GetMemberName $member
 }
 pe_fact $kind [$parent GetId $status] [$pin GetPinPosition $status] [pe_cv $name] [pe_cv $number] [pe_cv $member] [$pin GetIsNoConnect $status] $group
}
proc pe_visit {occurrence parent} {
 global status pe_root_name
 set instance [$occurrence GetPartInst $status]
 set id [$occurrence GetId $status]
 if {$instance eq "NULL"} {
  pe_fact OCC $id $parent $pe_root_name "" "" "" 0
 } else {
  set reference [pe_cs];set device [pe_cs]
  $instance GetReferenceDesignator $reference
  set placed [DboPartInstToDboPlacedInst $instance]
  if {$placed ne "NULL"} {$placed GetDeviceDesignator $device}
  set page [$instance GetOwner];set scene [$page GetOwner]
  set primitive [$instance IsPrimitive $status]
  pe_fact OCC $id $parent [pe_name $scene] [pe_name $page] [pe_cv $reference] [pe_cv $device] $primitive
  if {$primitive} {
   set ports [$occurrence NewChildrenIter $status $::IterDefs_PORTS]
   set port [$ports NextOccurrence $status]
   while {$port ne "NULL"} {
    pe_pin PIN [DboOccurrenceToDboPortOccurrence $port] ""
    set port [$ports NextOccurrence $status]
   }
   delete_DboOccurrenceChildrenIter $ports
  }
 }
 set children [$occurrence NewChildrenIter $status $::IterDefs_INSTS]
 set child [$children NextOccurrence $status]
 while {$child ne "NULL"} {
  pe_visit [DboOccurrenceToDboInstOccurrence $child] $id
  set child [$children NextOccurrence $status]
 }
 delete_DboOccurrenceChildrenIter $children
}
set status [DboState]
set session [DboTclHelper_sCreateSession]
set design [$session GetDesignAndSchematics [DboTclHelper_sMakeCString $pe_native] $status]
if {$design eq "NULL" || [$status Failed]} {error FLAT_OPEN_FAILED}
set root [$design GetRootOccurrence $status]
set root_name [pe_cs];$design GetRootName $root_name;set pe_root_name [pe_cv $root_name]
pe_visit $root ""
set flats [$design NewFlatNetsIter $status]
set flat [$flats NextFlatNet $status]
while {$flat ne "NULL"} {
 set ports [$flat NewPortOccurrencesIter $status $::IterDefs_PRIMITIVES]
 set port [$ports NextPortOccurrence $status]
 while {$port ne "NULL"} {
  pe_pin JOIN $port $flat
  set port [$ports NextPortOccurrence $status]
 }
 delete_DboFlatNetPortOccurrencesIter $ports
 set flat [$flats NextFlatNet $status]
}
delete_DboDesignFlatNetsIter $flats
DboTclHelper_sDeleteSession $session
