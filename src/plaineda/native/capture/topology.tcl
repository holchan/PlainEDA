proc pe_cs {} {return [DboTclHelper_sMakeCString]}
proc pe_cv {value} {return [DboTclHelper_sGetConstCharPtr $value]}
proc pe_name {object} {set value [pe_cs];$object GetName $value;return [pe_cv $value]}
proc pe_xy {point} {return [list [DboTclHelper_sGetCPointX $point] [DboTclHelper_sGetCPointY $point]]}
proc pe_fact {kind args} {
 set fields [list PLAINEDA_FACT $kind]
 foreach value $args {binary scan [encoding convertto utf-8 $value] H* encoded;lappend fields $encoded}
 puts [join $fields "\t"]
}
proc pe_group {net} {
 if {$net eq "NULL"} {return ""}
 set schematic [$net GetSchematicNet]
 if {$schematic eq "NULL"} {return $net}
 return $schematic
}
set status [DboState]
set session [DboTclHelper_sCreateSession]
set design [$session GetDesignAndSchematics [DboTclHelper_sMakeCString $pe_native] $status]
if {$design eq "NULL" || [$status Failed]} {error TOPOLOGY_OPEN_FAILED}
$design GetRootOccurrence $status
set scenes [$design NewViewsIter $status $::IterDefs_SCHEMATICS]
set view [$scenes NextView $status]
while {$view ne "NULL"} {
 set scene [DboViewToDboSchematic $view]
 set scene_name [pe_name $scene]
 set pages [$scene NewPagesIter $status];set page [$pages NextPage $status]
 while {$page ne "NULL"} {
  set page_name [pe_name $page]
  set instances [$page NewPartInstsIter $status];set instance [$instances NextPartInst $status]
  while {$instance ne "NULL"} {
   set reference [pe_cs];$instance GetReferenceDesignator $reference
   set device [pe_cs];set placed [DboPartInstToDboPlacedInst $instance]
   if {$placed ne "NULL"} {$placed GetDeviceDesignator $device}
   pe_fact REFERENCE $scene_name $page_name [pe_cv $reference] [pe_cv $device] [$instance GetUserEditAttributeOnProp [DboTclHelper_sMakeCString "Reference"]]
   set pins [$instance NewPinsIter $status 1 1];set pin [$pins NextPin $status]
   while {$pin ne "NULL"} {
    set name [pe_cs];$pin GetPinName $name
    set number [pe_cs];$pin GetPinNumber $number
    set position [$pin GetPinPosition $status]
    set net [$pin GetNet $status]
    lassign [pe_xy [$pin GetOffsetHotSpot $status]] x y
    pe_fact PIN $scene_name $page_name [pe_cv $reference] $position [pe_cv $name] [pe_cv $number] $x $y [pe_group $net] [$pin GetIsNoConnect $status] [$instance IsPrimitive $status] [pe_cv $device] [$pin GetIsShared $status]
    set pin [$pins NextPin $status]
   }
   delete_DboPartInstPinsIter $pins
   set instance [$instances NextPartInst $status]
  }
  delete_DboPagePartInstsIter $instances
  set wires [$page NewWiresIter $status];set wire [$wires NextWire $status]
  while {$wire ne "NULL"} {
   set net [$wire GetNet $status]
   lassign [pe_xy [$wire GetStartPoint $status]] x1 y1
   lassign [pe_xy [$wire GetEndPoint $status]] x2 y2
   set effective [pe_cs];$wire GetNetName $effective
   set authored [pe_cs];set computed [pe_cs]
   $net GetName $authored;$net ComputeNetName $computed
   pe_fact WIRE $scene_name $page_name $x1 $y1 $x2 $y2 [pe_group $net] [pe_cv $effective] [pe_cv $authored] [pe_cv $computed] [$net HasNonNGOverrider] [expr {[$wire GetObjectType] == $::DboBaseObject_WIRE_BUS}]
   set bus [DboNetToDboNetBus $net]
   if {$bus ne "NULL"} {
    set width [$bus GetWidth $status]
    for {set index 0} {$index < $width} {incr index} {
     set member [$bus GetMember $index $status]
     set effective [pe_cs];set authored [pe_cs];set computed [pe_cs]
     $member GetNetName $effective;$member GetName $authored;$member ComputeNetName $computed
     pe_fact MEMBER $scene_name $page_name $x1 $y1 $x2 $y2 $index [pe_group $member] [pe_cv $effective] [pe_cv $authored] [pe_cv $computed] [$member HasNonNGOverrider]
    }
   }
   set wire [$wires NextWire $status]
  }
  delete_DboPageWiresIter $wires
  set page [$pages NextPage $status]
 }
 delete_DboSchematicPagesIter $pages
 set view [$scenes NextView $status]
}
delete_DboLibViewsIter $scenes
DboTclHelper_sDeleteSession $session
